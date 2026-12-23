# Public handle check: `aligatr421`

Date: 2026-12-22 (UTC)
Method: unauthenticated public HTTP GET with a desktop browser user agent (`curl -L`). No login, no account creation, no reservation. "Appears available" means no public profile was returned - it is not a reservation.

| Platform | URL | HTTP | Page evidence | Result |
| --- | --- | ---: | --- | --- |
| Instagram | https://www.instagram.com/aligatr421/ | 200 | login/checkpoint wall; no profile or username data in the response | **UNVERIFIED** - cannot tell availability from the public response |
| TikTok | https://www.tiktok.com/@aligatr421 | 200 | embedded `webapp.user-detail` = `{"statusCode":10221,...}` with no `uniqueId` | Account not found -> **appears available** |
| YouTube | https://www.youtube.com/@aligatr421 | 404 | no channel page | **appears available** |
| Kick | https://kick.com/aligatr421 | 404 | no channel page | **appears available** |

Notes:

- A 200 response is not proof that a handle exists: Instagram serves a login/checkpoint wall for anonymous requests, so it is reported as unverified rather than guessed.
- A 404 is evidence that no public page exists at that handle today. It does not reserve the name.
- Handles can be taken at any time; recheck before creating an account.
- No account was created, logged into or reserved on any platform.

```json
{
  "handle": "aligatr421",
  "checked_at": "2026-12-22T00:40:00Z",
  "method": "unauthenticated curl GET with desktop user agent",
  "platforms": {
    "instagram": {"url": "https://www.instagram.com/aligatr421/", "http_status": 200, "evidence": "login/checkpoint wall, no profile data", "availability": "unverified"},
    "tiktok": {"url": "https://www.tiktok.com/@aligatr421", "http_status": 200, "evidence": "webapp.user-detail statusCode 10221, no uniqueId", "availability": "appears_available"},
    "youtube": {"url": "https://www.youtube.com/@aligatr421", "http_status": 404, "evidence": "no channel page", "availability": "appears_available"},
    "kick": {"url": "https://kick.com/aligatr421", "http_status": 404, "evidence": "no channel page", "availability": "appears_available"}
  }
}
```
