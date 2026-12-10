# ClimWeb Nextcloud Ingest

Publishes PDFs sent from Nextcloud as **Document/Bulletin Products** on ClimWeb Product pages.

## Endpoint

`POST /api/nextcloud-ingest/products/` with header `Authorization: Token <key>`

| Field | Required | Notes |
|---|---|---|
| `file` | one of these three | PDF as a multipart upload |
| `nextcloud_path` | | e.g. `/svc-climweb/files/Bulletins/daily.pdf`. ClimWeb downloads it over WebDAV |
| `file_url` | | WebDAV/download URL on your Nextcloud. ClimWeb downloads it |
| `product_page` | yes | id of the Product page (see `GET` below) |
| `product_type` | yes | Product Item Type id, name (`Daily Bulletin`) or label (`Agromet - Daily Bulletin`) |
| `date` | no | `YYYY-MM-DD`, default today ("Effective from") |
| `valid_until` | no | `YYYY-MM-DD` ("Effective until") |
| `title` | no | Title of a new Product Item page, default e.g. `10 December 2026` |
| `description` | no | Plain-text summary |
| `document_title` | no | Default: the file name |
| `collection` | no | Wagtail collection id for the document, default root |
| `group_by_date` | no | Default `true`: add to an existing item page with the same date instead of creating a new one |

Any field can also be sent in the query string, so a fixed webhook URL can carry `product_page` and `product_type`.
A Nextcloud Webhook Listeners payload (`{"event": {"node": {"path": ...}}}`) is understood as `nextcloud_path`.

Behaviour:
- Published immediately. Item pages that have unpublished edits are never appended to (a new page is created instead), so no one's draft gets published by accident.
- The same file sent again is not duplicated (matched by SHA-1); the response is `200 {"status": "already_published"}`.
- The response has `status` (`created` / `appended` / `already_published`), `product_item_page`, `page_url`, `document`, `document_url`.
- Errors return `{"error": "..."}` with 400/403/404/413/415/502.

`GET /api/nextcloud-ingest/products/` lists Product pages with their ids and item types.

## One-time setup in ClimWeb

1. Create a user for Nextcloud (e.g. `nextcloud-bot`) in a group that can **add + publish** pages under the target
   Product page(s) and **add documents**. Don't use a superuser.
2. Get its token: `curl -X POST http://<climweb>/api/token/ -d username=nextcloud-bot -d password=...`
   (or Django admin → Auth Token → Tokens).

## Triggering from Nextcloud

**A. Nextcloud uploads the file (simplest; no ClimWeb-side Nextcloud credentials needed).**
For example a Flow "Run script" (workflow_script app) action:

```sh
curl -fsS -H "Authorization: Token $CLIMWEB_TOKEN" \
  -F "file=@%f" -F product_page=12 -F "product_type=Daily Bulletin" \
  http://192.168.1.102/api/nextcloud-ingest/products/
```

**B. Nextcloud sends a webhook; ClimWeb fetches the file.** For the Webhook Listeners app (Nextcloud 30+), register a
listener for `OCP\Files\Events\Node\NodeCreatedEvent` with:
- URI: `http://192.168.1.102/api/nextcloud-ingest/products/?product_page=12&product_type=Daily%20Bulletin`
- auth method `header`, auth data `{"Authorization": "Token <key>"}`
- a filter on `event.node.path` for your folder, so only that folder triggers it

Then set these in ClimWeb's `.env` and recreate the climweb containers:

```
NEXTCLOUD_INGEST_BASE_URL=https://cloud.example.org
NEXTCLOUD_INGEST_USERNAME=svc-climweb       # the Nextcloud account that owns the watched folder
NEXTCLOUD_INGEST_APP_PASSWORD=<app password> # Nextcloud → Settings → Security → App passwords
```

`nextcloud_path` must belong to `NEXTCLOUD_INGEST_USERNAME` (WebDAV only serves a user's own files), and
`file_url` must be on `NEXTCLOUD_INGEST_BASE_URL`; other hosts are refused.

## Development notes

- Mounted into the climweb containers by `docker-compose-dev.yml`; requires `CLIMWEB_PLUGIN_DIR=/climweb/plugins`.
- The plugin is pip-installed when the container is created, so after editing code run
  `docker compose -f docker-compose-dev.yml up -d --force-recreate climweb climweb_celery_worker climweb_celery_beat`.
- nginx `client_max_body_size` is 60m; `NEXTCLOUD_INGEST_MAX_MB` (default 50) is the app-side limit.
