# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

EBOX_TIMEOUT = 20
EBOX_PAGE_SIZE = 100  # API max

# Social Security OAuth v5 (private_key_jwt client assertion, signed with the ChaMan X.509 certificate key).
EBOX_TOKEN_URL = "https://services.socialsecurity.be/REST/oauth/v5/token"  # This is the same for sim and prod
EBOX_PROVIDER_REGISTRY_URL = {
    'sim': "https://services-sim.socialsecurity.be/REST/ebox/enterprise/federation/documentProviderRegistry/v1/messageRegistries",
    'prod': "https://services.socialsecurity.be/REST/ebox/enterprise/federation/documentProviderRegistry/v1/messageRegistries",
}
EBOX_SCOPE = 'scope:document:management:ws-eboxrestentreprise:eboxrepresentativeconsultation'
# A cached token is renewed when it expires within this delay, so that it can't expire during a sync.
EBOX_TOKEN_SAFETY_MARGIN = timedelta(seconds=60)
