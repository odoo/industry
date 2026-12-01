-- Odoo.sh staging copies must never publish to the production portfolio.
UPDATE immoweb_backend
   SET enabled = false,
       boost_enabled = false,
       api_key = NULL,
       auth_password = NULL,
       access_token = NULL,
       refresh_token = NULL,
       last_error = 'Publishing was disabled when this database was neutralized.';

UPDATE immoweb_boost
   SET state = 'failed', message = 'Cancelled when this database was neutralized.'
 WHERE state = 'queued';
