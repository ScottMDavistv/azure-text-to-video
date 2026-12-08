"""Video Render 4.3 owner-only Studio gateway (read-only build).

Serves the Studio sign-in shell and forwards an explicit allowlist of
project-read routes to one fixed private API origin, after verifying the
caller's Entra access token and the deployment's owner binding.

This build has no write path and no switch that adds one.
"""
