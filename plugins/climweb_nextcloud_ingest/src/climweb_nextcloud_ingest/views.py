"""
POST /api/nextcloud-ingest/products/  -> publish a PDF as a "Document/Bulletin Product"
GET  /api/nextcloud-ingest/products/  -> list product pages and their item types (for configuring triggers)

Auth: DRF token ("Authorization: Token <key>"). The token's user needs Wagtail permission
to add and publish pages under the target product page, and to add documents.
"""
import hashlib
import logging
import os
import re
import uuid
from urllib.parse import quote, unquote, urlparse

import requests
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import escape
from django.utils.text import get_valid_filename, slugify
from rest_framework.authentication import TokenAuthentication
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from wagtail.coreutils import find_available_slug
from wagtail.documents import get_document_model
from wagtail.documents.permissions import permission_policy as document_permission_policy
from wagtail.models import Collection, Page
from wagtailcache.cache import clear_cache

from climweb.base.models import ProductItemType
from climweb.pages.products.models import ProductItemPage, ProductPage, SubNationalProductPage

logger = logging.getLogger(__name__)

PRODUCT_PARENT_TYPES = (ProductPage, SubNationalProductPage)
NEXTCLOUD_EVENT_PATH = re.compile(r"^/(?P<user>[^/]+)/files/(?P<rest>.+)$")


class IngestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _env(name, default=""):
    return os.environ.get(name, default).strip()


def _max_bytes():
    return int(_env("NEXTCLOUD_INGEST_MAX_MB", "50")) * 1024 * 1024


# ---------------------------------------------------------------------------
# Request parsing
# ---------------------------------------------------------------------------

def _collect_params(request):
    """Merge query-string and body params. Query params let a fixed webhook URL carry
    settings (product page, type) when the caller can't customise the body, e.g. the
    Nextcloud Webhook Listeners app."""
    params = request.query_params.dict()
    body = request.data
    if hasattr(body, "dict"):  # QueryDict from multipart/form
        body = body.dict()
    if isinstance(body, dict):
        for key, value in body.items():
            if key not in ("file", "event", "user", "time"):
                params[key] = value
        # Nextcloud Webhook Listeners payload: {"event": {"node": {"path": "/user/files/..."}}}
        node = (body.get("event") or {}).get("node") if isinstance(body.get("event"), dict) else None
        if isinstance(node, dict) and node.get("path") and "nextcloud_path" not in params:
            params["nextcloud_path"] = node["path"]
    return params


def _get_parent(params, user):
    raw = params.get("product_page") or params.get("product_page_id")
    if not raw:
        raise IngestError("'product_page' (the id of the Product page) is required.")
    try:
        parent = Page.objects.get(pk=int(raw)).specific
    except (ValueError, Page.DoesNotExist):
        raise IngestError(f"Product page {raw!r} not found.", 404)
    if not isinstance(parent, PRODUCT_PARENT_TYPES):
        raise IngestError(f"Page {parent.pk} ({parent.title}) is not a Product page.")

    perms = parent.permissions_for_user(user)
    if not (perms.can_add_subpage() and perms.can_publish_subpage()):
        raise IngestError(f"User '{user}' may not add and publish pages under '{parent.title}'.", 403)
    return parent


def _get_item_type(parent, raw):
    """Accept an item type id, its name, or its 'Category - Type' label."""
    if not raw:
        raise IngestError("'product_type' is required (id or name of a Product Item Type).")
    choices = parent.product.product_item_types  # [(pk, "Category - Type"), ...]
    if not choices:
        raise IngestError(f"Product '{parent.product}' has no item types configured.")
    allowed_ids = {pk for pk, _ in choices}
    raw = str(raw).strip()

    if raw.isdigit() and int(raw) in allowed_ids:
        return ProductItemType.objects.get(pk=int(raw))

    for pk, label in choices:
        if label.casefold() == raw.casefold():
            return ProductItemType.objects.get(pk=pk)

    by_name = list(ProductItemType.objects.filter(pk__in=allowed_ids, name__iexact=raw))
    if len(by_name) == 1:
        return by_name[0]

    options = ", ".join(f"{pk}: {label}" for pk, label in choices)
    reason = "is ambiguous" if by_name else "is not valid"
    raise IngestError(f"product_type {raw!r} {reason} for '{parent.title}'. Options: {options}")


def _get_date(params, key, default=None):
    raw = params.get(key)
    if not raw:
        return default
    value = parse_date(str(raw)[:10])
    if not value:
        raise IngestError(f"'{key}' must be a date in YYYY-MM-DD format.")
    return value


def _truthy(value, default):
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Getting the file
# ---------------------------------------------------------------------------

def _download(url, filename):
    username, password = _env("NEXTCLOUD_INGEST_USERNAME"), _env("NEXTCLOUD_INGEST_APP_PASSWORD")
    auth = (username, password) if username else None
    try:
        with requests.get(url, auth=auth, stream=True, timeout=(10, 120)) as resp:
            if resp.status_code != 200:
                raise IngestError(f"Nextcloud returned HTTP {resp.status_code} for the file.", 502)
            chunks, size = [], 0
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                size += len(chunk)
                if size > _max_bytes():
                    raise IngestError("File is larger than NEXTCLOUD_INGEST_MAX_MB.", 413)
                chunks.append(chunk)
    except requests.RequestException as exc:
        raise IngestError(f"Could not download file from Nextcloud: {exc}", 502)
    return b"".join(chunks), filename


def _get_file(request, params):
    """Return (bytes, filename) from a multipart upload, a Nextcloud path or a Nextcloud URL."""
    upload = request.FILES.get("file")
    if upload:
        if upload.size > _max_bytes():
            raise IngestError("File is larger than NEXTCLOUD_INGEST_MAX_MB.", 413)
        return upload.read(), upload.name

    base = _env("NEXTCLOUD_INGEST_BASE_URL").rstrip("/")
    nc_path, file_url = params.get("nextcloud_path"), params.get("file_url")
    if not (nc_path or file_url):
        raise IngestError("Send the PDF as multipart field 'file', or give 'nextcloud_path' or 'file_url'.")
    if not base:
        raise IngestError("Fetching from Nextcloud needs NEXTCLOUD_INGEST_BASE_URL set on the ClimWeb server.", 500)

    if nc_path:
        # "/alice/files/Bulletins/x.pdf" -> {base}/remote.php/dav/files/alice/Bulletins/x.pdf
        match = NEXTCLOUD_EVENT_PATH.match(nc_path)
        if not match:
            raise IngestError("'nextcloud_path' must look like /<user>/files/<folder>/<file>.pdf")
        nc_user, rest = match["user"], match["rest"]
        configured = _env("NEXTCLOUD_INGEST_USERNAME")
        if configured and nc_user != configured:
            raise IngestError(
                f"File belongs to Nextcloud user '{nc_user}', but ClimWeb signs in as '{configured}'. "
                f"Trigger on a folder owned by '{configured}', or upload the file directly.", 400)
        url = f"{base}/remote.php/dav/files/{quote(nc_user)}/{quote(rest)}"
        return _download(url, rest.rsplit("/", 1)[-1])

    # Only fetch from the configured Nextcloud, never arbitrary hosts (SSRF protection).
    parsed, allowed = urlparse(file_url), urlparse(base)
    if (parsed.scheme, parsed.netloc) != (allowed.scheme, allowed.netloc) or \
            not parsed.path.startswith(allowed.path.rstrip("/") + "/"):
        raise IngestError("'file_url' must point to the Nextcloud at NEXTCLOUD_INGEST_BASE_URL.", 400)
    return _download(file_url, unquote(parsed.path.rsplit("/", 1)[-1]))


# ---------------------------------------------------------------------------
# Creating the document and page
# ---------------------------------------------------------------------------

def _get_or_create_document(content, filename, params, user):
    Document = get_document_model()
    file_hash = hashlib.sha1(content).hexdigest()
    existing = Document.objects.filter(file_hash=file_hash).first()
    if existing:
        return existing, False

    if not document_permission_policy.user_has_permission(user, "add"):
        raise IngestError(f"User '{user}' may not add documents.", 403)

    collection = Collection.get_first_root_node()
    if params.get("collection"):
        collection = Collection.objects.filter(pk=params["collection"]).first()
        if not collection:
            raise IngestError(f"Collection {params['collection']!r} not found.", 404)

    title = params.get("document_title") or os.path.splitext(filename)[0].replace("_", " ")
    document = Document(title=title[:255], collection=collection, uploaded_by_user=user)
    document.file.save(get_valid_filename(filename), ContentFile(content), save=False)
    document._set_document_file_metadata()
    document.save()
    return document, True


def _find_page_with_document(parent, document_id):
    for page in ProductItemPage.objects.child_of(parent):
        for block in page.products.raw_data:
            if block.get("type") == "document_product" and block.get("value", {}).get("document") == document_id:
                return page
    return None


def _publish(page, user):
    page.save_revision(user=user, log_action=True).publish(user=user)
    # wagtail-cache only clears itself on admin publishes, so visitors would keep seeing
    # the old page. Clear it once the DB transaction has committed.
    transaction.on_commit(clear_cache)


class ProductDocumentIngestView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        pages = []
        for model in PRODUCT_PARENT_TYPES:
            for page in model.objects.live().select_related("product"):
                pages.append({
                    "product_page": page.pk,
                    "title": page.title,
                    "url": page.full_url,
                    "product_types": [{"id": pk, "label": label} for pk, label in page.product.product_item_types],
                })
        return Response({"product_pages": pages})

    def post(self, request):
        try:
            return self._ingest(request)
        except IngestError as exc:
            logger.warning("Nextcloud ingest rejected: %s", exc.message)
            return Response({"error": exc.message}, status=exc.status)

    def _ingest(self, request):
        user = request.user
        params = _collect_params(request)

        parent = _get_parent(params, user)
        item_type = _get_item_type(parent, params.get("product_type"))
        date = _get_date(params, "date", timezone.localdate())
        valid_until = _get_date(params, "valid_until")
        if valid_until and valid_until < date:
            raise IngestError("'valid_until' cannot be earlier than 'date'.")

        content, filename = _get_file(request, params)
        if not content.startswith(b"%PDF-"):
            raise IngestError(f"'{filename}' is not a PDF.", 415)
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"

        with transaction.atomic():
            document, doc_created = _get_or_create_document(content, filename, params, user)

            # Same file sent twice (e.g. a "file written" trigger firing again): don't duplicate.
            if not doc_created:
                existing_page = _find_page_with_document(parent, document.pk)
                if existing_page:
                    return Response(self._result(existing_page, document, "already_published"), status=200)

            thumbnail = document.get_thumbnail()
            description = params.get("description", "").strip()
            block = {
                "type": "document_product",
                "id": str(uuid.uuid4()),
                "value": {
                    "product_type": str(item_type.pk),
                    "date": date.isoformat(),
                    "valid_until": valid_until.isoformat() if valid_until else None,
                    "document": document.pk,
                    "auto_generate_thumbnail": True,
                    "thumbnail": thumbnail.pk if thumbnail else None,
                    "description": f"<p>{escape(description).replace(chr(10), '<br/>')}</p>" if description else "",
                },
            }

            # By default, bulletins for the same date go on one Product Item page.
            # Skip pages with unpublished edits so we never publish someone's draft.
            page = None
            if _truthy(params.get("group_by_date"), True):
                page = (ProductItemPage.objects.child_of(parent).live().filter(date=date)
                        .exclude(has_unpublished_changes=True).order_by("-first_published_at").first())

            if page:
                page.products = list(page.products.raw_data) + [block]
                if valid_until and (not page.valid_until or valid_until > page.valid_until):
                    page.valid_until = valid_until
                _publish(page, user)
                action = "appended"
            else:
                title = (params.get("title") or date.strftime("%d %B %Y"))[:255]
                page = ProductItemPage(
                    title=title,
                    slug=find_available_slug(parent, slugify(title) or "item"),
                    date=date,
                    valid_until=valid_until,
                    products=[block],
                    owner=user,
                    live=False,
                )
                parent.add_child(instance=page)
                _publish(page, user)
                action = "created"

        page.refresh_from_db()
        logger.info("Nextcloud ingest: %s '%s' on page %s", action, filename, page.pk)
        return Response(self._result(page, document, action), status=201 if action == "created" else 200)

    @staticmethod
    def _result(page, document, action):
        return {
            "status": action,
            "product_item_page": page.pk,
            "page_url": page.full_url,
            "document": document.pk,
            "document_url": document.url,
        }
