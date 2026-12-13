"""Fixed values for the 4.3 owner Studio gateway.

These are constants on purpose: none of them can be changed by environment,
request or upstream content. Changing any of them is a code change and needs
a new review.
"""

# Entra (single tenant). Values match frontend/src/entraAuth.ts and
# frontend/.env.example at the reviewed base.
TENANT_ID = "773e9051-c546-4b75-9432-90f4f8242660"
ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
JWKS_HOST = "login.microsoftonline.com"
JWKS_PATH = f"/{TENANT_ID}/discovery/v2.0/keys"
# v2 access tokens carry the API application (client) ID as the audience.
API_AUDIENCE = "a5a09b74-aead-455f-9de7-9b844c8a8465"
REQUIRED_SCOPE = "access_as_user"
# The existing Studio SPA registration. Tokens issued to any other client
# (for example the pre-authorized Azure CLI) are refused at this entry.
STUDIO_SPA_CLIENT_ID = "6d5e9e96-8be6-445c-9176-3b67d020612c"
TOKEN_LEEWAY_SECONDS = 30
MAX_TOKEN_BYTES = 8192

# The one upstream. HTTPS only, default port, no path prefix.
UPSTREAM_HOST = "ca-textvideo-api-v44-pilot.internal.livelystone-efc4330f.eastus.azurecontainerapps.io"
UPSTREAM_PORT = 443
UPSTREAM_ORIGIN = "https://" + UPSTREAM_HOST
UPSTREAM_TIMEOUT_SECONDS = 20.0

# This entry's own public origin (used for security headers only).
STUDIO_ORIGIN = "https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io"

# Response bounds. The video bound matches backend/video_routes.py.
MAX_JSON_BYTES = 1024 * 1024
MAX_VIDEO_BYTES = 100 * 1024 * 1024
MAX_JWKS_BYTES = 64 * 1024
JWKS_TTL_SECONDS = 3600
JWKS_MIN_REFRESH_SECONDS = 300
