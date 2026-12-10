# ClimWeb Nextcloud Ingest plugin

A [ClimWeb](https://github.com/wmo-raf/climweb) plugin that lets Nextcloud publish PDF bulletins
to ClimWeb Product pages via a token-authenticated API.

- Plugin code and setup: [plugins/climweb_nextcloud_ingest/README.md](plugins/climweb_nextcloud_ingest/README.md)
- API reference for callers: [plugins/climweb_nextcloud_ingest/API.md](plugins/climweb_nextcloud_ingest/API.md)

## Install

Add this repo to ClimWeb's `.env` and recreate the climweb containers:

```
CLIMWEB_PLUGIN_DIR=/climweb/plugins
CLIMWEB_PLUGIN_GIT_REPOS=https://github.com/Lesotho-Meteorological-Services/climweb-nextcloud-ingest.git
```

Or mount `plugins/climweb_nextcloud_ingest` into the containers at `/climweb/plugins/climweb_nextcloud_ingest`.

Tested with ClimWeb v1.3.0 (Wagtail 7.3).
