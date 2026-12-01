# Frontend hosting stack

CloudFormation stack `tessera-<env>-frontend`: serves the React app ([frontend/](../../frontend/))
over HTTPS from a private S3 bucket through CloudFront. Deploy it after the shared and catalogue
stacks.

| Resource | Name (dev) | Notes |
|---|---|---|
| S3 bucket | `tessera-dev-frontend-<account>-<region>` | The `npm run build` output; public access blocked, HTTPS only, encrypted |
| Origin Access Control | `tessera-dev-frontend` | CloudFront signs its requests to S3 (SigV4); the bucket policy allows only this distribution, `s3:GetObject` only |
| CloudFront Function | `tessera-dev-spa-rewrite` | Paths without a file extension (`/events/<id>`, `/auth/callback`) get `/index.html`; React Router shows the page |
| CloudFront distribution | `<id>.cloudfront.net` | HTTPS (redirects HTTP), GET/HEAD only, managed CachingOptimized + SecurityHeadersPolicy, North America + Europe edges |

## Published SSM parameters

| Parameter | Value | Read by |
|---|---|---|
| `/tessera/<env>/frontend/url` | `https://<id>.cloudfront.net` | `scripts/deploy.ps1`: added to Cognito callback/logout URLs (shared) and CORS origins (catalogue) |
| `/tessera/<env>/frontend/bucket-name` | Site bucket | `scripts/deploy.ps1 frontend`: where the build is uploaded |

## Caching

`deploy.ps1 frontend` uploads the build with explicit content types and `Cache-Control`
headers, and CloudFront's CachingOptimized policy follows them:

- **`assets/*`**: `public, max-age=31536000, immutable`. Vite puts a content hash in these file
  names, so a changed file always has a new name and can be cached for a year.
- **Everything else** (`index.html`, `favicon.svg`): `no-cache`, so browsers and CloudFront
  check for a new version on every visit.

A new deploy is visible straight away; no cache invalidation is needed.

## Not yet public

The site is reachable by anyone who knows its URL, and the login page lets real people sign
up. Don't share the URL until the "before sharing the hosted app" items in CLAUDE.md are done
(delete my account, privacy note before sign-up, cleanup of unconfirmed sign-ups, bot
protection).

## Cost

About $0:
- CloudFront's always-free tier covers 1 TB of transfer and 10M requests a month, and
  CloudFront Functions 2M invocations.
- The bucket holds about 1 MB.
- There are no access logs and no WAF.

## Commands (PowerShell)

```powershell
# from this folder: tests and checks
py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements-dev.txt
pytest                         # template policy tests + the CloudFront Function run in Node
sam validate --lint            # cfn-lint checks (local)

# from the repo root: deploy the stack, build and upload the app
$env:AWS_PROFILE = "tessera-dev"
.\scripts\deploy.ps1 frontend
# first deploy only: let Cognito and the Catalogue API accept the new URL
.\scripts\deploy.ps1 shared
.\scripts\deploy.ps1 catalogue
```

**Teardown** (CloudFormation can't delete a non-empty bucket, so empty it first; deleting the
distribution takes a few minutes):

```powershell
aws s3 rm "s3://$(aws ssm get-parameter --name /tessera/dev/frontend/bucket-name --query Parameter.Value --output text)" --recursive
sam delete --stack-name tessera-dev-frontend
# then redeploy shared and catalogue to remove the URL from Cognito and CORS
```
