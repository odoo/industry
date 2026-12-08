"""Shared transport for Immoweb authentication, publication and Rocket Boost."""

import base64
import json
import time

import requests


class ImmowebError(Exception):
    def __init__(self, message, *, retryable=False, uncertain=False, details=None):
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain
        self.details = details


class ImmowebClient:
    def __init__(self, backend):
        self.backend = backend
        suffix = ".test" if backend.environment == "test" else ""
        self.pipeline_url = f"https://classifieds{suffix}.immowebapi.be/pipeline/3"
        self.visibility_url = f"https://visibility.classifieds{suffix}.immowebapi.be/rocketboost/1"
        self.auth_url = f"https://users{suffix}.immowebapi.be/management/1/authentication"

    def _http(self, method, url, *, payload=None, params=None, token=None, submitting=False):
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-api-key": self.backend.api_key,
            "x-client-source": self.backend.source_system,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = requests.request(
                method, url, headers=headers, json=payload, params=params,
                timeout=(3.05, 12), allow_redirects=False,
            )
        except requests.RequestException:
            # A lost response does not prove that Immoweb rejected a submission.
            raise ImmowebError(
                "No response from Immoweb. The request outcome is unknown."
                if submitting else "Cannot reach Immoweb.",
                retryable=not submitting, uncertain=submitting,
            ) from None
        return response

    @staticmethod
    def _json(response, *, submitting=False):
        try:
            data = response.json()
        except ValueError:
            raise ImmowebError(
                "Immoweb returned an unreadable response.",
                retryable=not submitting, uncertain=submitting,
            ) from None
        if not isinstance(data, dict):
            raise ImmowebError(
                "Immoweb returned an unexpected response.",
                retryable=not submitting, uncertain=submitting,
            )
        return data

    def _authenticate(self, *, force=False):
        backend = self.backend
        if backend.access_token and not force:
            try:
                part = backend.access_token.split(".")[1]
                claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
                # This only schedules refresh; Immoweb verifies the signature.
                if claims.get("exp", 0) > time.time() + 60:
                    return backend.access_token
            except (ValueError, IndexError, TypeError):
                return backend.access_token
        if backend.refresh_token:
            payload = {"refreshToken": backend.refresh_token}
        elif backend.auth_username and backend.auth_password:
            payload = {
                "username": backend.auth_username,
                "password": backend.auth_password,
                "site": "PRO",
                "keepAlive": "SITE",
            }
        elif backend.access_token and not force:
            return backend.access_token
        else:
            raise ImmowebError("Configure an Immoweb login or a valid refresh token in Settings.")
        response = self._http("POST", self.auth_url, payload=payload)
        if response.status_code != 200:
            raise ImmowebError(
                f"Immoweb authentication failed (HTTP {response.status_code}). Update the credentials in Settings.",
                retryable=response.status_code == 429 or response.status_code >= 500,
            )
        data = self._json(response)
        if not isinstance(data.get("token"), str) or not data["token"]:
            raise ImmowebError("Immoweb authentication did not return an access token.")
        values = {"access_token": data["token"]}
        if data.get("refreshToken"):
            values["refresh_token"] = data["refreshToken"]
        backend.write(values)
        # Workers use an independent cursor. Persist rotated tokens before use.
        backend.env.cr.commit()
        return data["token"]

    def request(self, method, path, payload=None, *, service="pipeline", params=None):
        submitting = method in ("POST", "PUT")
        url = {"pipeline": self.pipeline_url, "visibility": self.visibility_url}[service] + path
        token = self._authenticate()
        response = self._http(
            method, url, payload=payload, params=params,
            token=token, submitting=submitting,
        )
        if response.status_code == 401:
            token = self._authenticate(force=True)
            response = self._http(
                method, url, payload=payload, params=params,
                token=token, submitting=submitting,
            )
        expected = 201 if service == "pipeline" and submitting else 200
        if response.status_code != expected:
            status = response.status_code
            details = {}
            try:
                body = response.json()
                if isinstance(body, dict):
                    details = {key: body[key] for key in ("type", "code", "message", "error", "errors", "warnings") if key in body}
            except ValueError:
                pass
            # Do not log raw responses: they can contain credentials or private data.
            message = f"Immoweb returned HTTP {status} for {path}."
            error = details.get("error")
            reason = error.get("message") if isinstance(error, dict) else details.get("message")
            if isinstance(reason, str):
                message += " " + reason
            raise ImmowebError(
                message,
                retryable=status == 429 or (not submitting and status >= 500),
                uncertain=submitting and (status == 408 or status >= 500 or 200 <= status < 400),
                details=details,
            )
        return self._json(response, submitting=submitting)
