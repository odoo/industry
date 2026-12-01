-- Odoo.sh staging copies must never publish to the production portfolio.
UPDATE immoweb_backend
   SET enabled = false,
       api_key = NULL,
       auth_password = NULL,
       access_token = NULL,
       refresh_token = NULL,
       last_error = 'Publishing was disabled when this database was neutralized.';
