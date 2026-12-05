# Studio 4.2.1 access

Normal Studio retains the existing Entra authentication, project-owner checks,
and private video authorization. My Jobs returns only confirmed jobs owned by
the signed-in owner of the selected project. Search is paginated and reopening
is read-only; it never submits or queues work.

Studio Admin is off unless the API process explicitly sets all three:

- `ENABLE_STUDIO_ADMIN=true`
- `STUDIO_ADMIN_TENANT_ID`: the canonical tenant UUID in the verified token
- `STUDIO_ADMIN_OBJECT_ID`: the canonical Entra object UUID for the designated
  operator, not their email, application ID, or internal project user ID

Re-use the verified Entra issuer, API audience and active internal mapping.
The configured account also needs current read access to the selected project.
Do not place the identifiers in a frontend feature flag or use the UI's
visibility as authorization. The API rechecks both identity and project on every
Admin endpoint. Do not enable or deploy the feature without separate approval.

All Jobs returns status, owner, duration and recorded estimate or verified
settled cost when available. Opening one job loads its prompt. Preview and
download validate the existing private artifact and require the existing
video-download gate. The API confirms an audit row with actor, project, job,
action and time in the jobs table before releasing prompt or video content.
An audit write failure holds the request. There are no permission edits.

Admin Demo operates on a synthetic fixture in browser memory. It has no API
client, queue, durable job, finance operation, provider call or real video.
An unsigned test harness is not a route into Studio Admin. Existing paid
switches, approval, settlement and rendering paths remain unchanged.
