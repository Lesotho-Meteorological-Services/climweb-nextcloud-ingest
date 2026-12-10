# ClimWeb Bulletin Ingest API: Reference for the Nextcloud Agent

This API publishes PDF weather bulletins from Nextcloud to the ClimWeb website.
Each PDF you send appears on a public Product page within seconds. **It is published immediately, with no review step.**

---

## 1. Connection

| | |
|---|---|
| Base URL | `http://192.168.1.102` (plain HTTP, reachable only on the local network) |
| Auth header | `Authorization: Token <TOKEN>` |
| Token | Supplied separately by the ClimWeb operator. Never log it or put it in URLs. |
| Account | `nextcloud-bot`. It may only publish under the **Products** section and add documents. |
| Max file size | 50 MB |
| Accepted files | PDF only. The content must start with `%PDF-`; the file extension alone isn't enough. |

---

## 2. Current targets

| Product page | `product_page` | `product_type` (name or id) |
|---|---|---|
| Daily Weather Forecast | `15` | `Daily Weather Forecast` or `7` |

These ids can change as the site grows. Always confirm them with the discovery endpoint (section 3) before configuring a new trigger.

---

## 3. Discover product pages and types

```
GET /api/nextcloud-ingest/products/
Authorization: Token <TOKEN>
```

Response `200`:

```json
{
  "product_pages": [
    {
      "product_page": 15,
      "title": "Daily Weather Forecast",
      "url": "http://localhost/products/daily-weather-forecast/",
      "product_types": [
        { "id": 7, "label": "Weather Forecasts - Daily Weather Forecast" }
      ]
    }
  ]
}
```

---

## 4. Publish a bulletin

```
POST /api/nextcloud-ingest/products/
Authorization: Token <TOKEN>
Content-Type: multipart/form-data
```

### Fields

| Field | Required | Format | Meaning |
|---|---|---|---|
| `file` | **yes** | multipart file | The PDF. |
| `product_page` | **yes** | integer | Target Product page id (section 2 or 3). |
| `product_type` | **yes** | id, name or label | E.g. `7`, `Daily Weather Forecast`, or `Weather Forecasts - Daily Weather Forecast`. Matching ignores case. |
| `date` | no | `YYYY-MM-DD` | "Effective from" date. **Default: today on the server.** Set it explicitly when the bulletin is for another day. |
| `valid_until` | no | `YYYY-MM-DD` | "Effective until" date. Must not be earlier than `date`. |
| `description` | no | plain text | Summary shown under the PDF. Newlines are kept. HTML is escaped (shown as text). |
| `title` | no | text, ≤255 chars | Title of a **new** bulletin page. Default: the date, e.g. `10 December 2026`. Ignored when the PDF is added to an existing page. |
| `document_title` | no | text | Title of the stored PDF. Default: file name without extension. |
| `group_by_date` | no | `true` / `false` | Default `true`: if a bulletin page for the same `date` already exists, add the PDF to it. `false`: always create a new page. |

Every field except `file` can also be passed in the query string (e.g. `?product_page=15&product_type=7`). Body values override query values.

### Example

```sh
curl -sS -X POST "http://192.168.1.102/api/nextcloud-ingest/products/" \
  -H "Authorization: Token $CLIMWEB_TOKEN" \
  -F "file=@/path/to/forecast-2026-12-11.pdf" \
  -F "product_page=15" \
  -F "product_type=Daily Weather Forecast" \
  -F "date=2026-12-11" \
  -F "valid_until=2026-12-12" \
  -F "description=Sunny morning, afternoon thunderstorms in the north."
```

### Success responses

```json
{
  "status": "created",
  "product_item_page": 16,
  "page_url": "http://localhost/products/daily-weather-forecast/11-december-2026/",
  "document": 7,
  "document_url": "/documents/7/forecast-2026-12-11.pdf"
}
```

| HTTP | `status` | Meaning |
|---|---|---|
| 201 | `created` | New bulletin page created and published. |
| 200 | `appended` | PDF added to the existing page for that date and republished. |
| 200 | `already_published` | This exact file (same bytes) is already on this product page. Nothing changed. |

The host in `page_url` may show `localhost`. Use the **path** with the base URL from section 1, e.g. `http://192.168.1.102/products/daily-weather-forecast/11-december-2026/`.

---

## 5. Errors

Errors return JSON `{"error": "<human-readable message>"}`, except 401, which returns `{"detail": "..."}`.

| HTTP | Cause | What to do |
|---|---|---|
| 400 | Missing or invalid field: no `product_page`, unknown `product_type` (the message lists valid options), bad date format, `valid_until` < `date`, no file | Fix the request. **Don't retry unchanged.** |
| 401 | Missing or invalid token | Stop and alert the operator. |
| 403 | Token's user lacks permission for that page | Stop and alert the operator. |
| 404 | `product_page` doesn't exist | Re-check ids with `GET` (section 3). |
| 413 | File over 50 MB | Don't retry. |
| 415 | File isn't a PDF | Don't retry. |
| 500 / 502 / 503 / 504, or network error | Server busy, restarting or unreachable | Retry with backoff (e.g. 30 s, 2 min, 10 min, then alert). |

---

## 6. Behaviour to rely on

- **Retries are safe.** Re-sending the same file returns `already_published` and never creates a duplicate. Retry freely after timeouts.
- **A changed file is a new file.** If a bulletin is corrected and re-uploaded with different content, it's added **alongside** the old one, not replacing it. Old versions have to be removed by a person in the ClimWeb admin (`/cms-admin/`).
- **One page per date.** By default all PDFs with the same `date` and `product_page` end up on one bulletin page.
- **Thumbnails** are generated automatically from the first page of the PDF.
- **Response time:** usually under 10 seconds; allow up to 120 s for large PDFs.

---

## 7. Not available right now

- **Sending a Nextcloud path or URL instead of the file** (`nextcloud_path`, `file_url`, or raw Webhook Listeners payloads) is built in but **not configured** on this server. Those requests fail with HTTP 500, "Fetching from Nextcloud needs NEXTCLOUD_INGEST_BASE_URL…". **Always upload the file as multipart `file`.**
- **Updating or deleting** bulletins isn't supported over the API.
- **The general Wagtail API** (`/api/v2/`) is read-only and only lists documents (`/api/v2/documents/`, `/api/v2/documents/<id>/`), images and media. There's no `pages` endpoint. You don't need it to publish.

---

## 8. Recommended trigger flow

1. A new PDF lands in the watched Nextcloud folder.
2. Work out `date` from the file name or bulletin metadata if you can; otherwise leave it out (today).
3. `POST` it as in section 4.
4. On `201` or `200`: record `page_url`, and optionally move the file to a "Published" folder.
5. On `4xx`: move the file to a "Failed" folder and record the `error` message.
6. On `5xx` or a network error: retry with backoff, then treat it as failed.
