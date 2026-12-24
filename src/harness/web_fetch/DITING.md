# Recommended Diting parameters for LexBench-Web-Fetch v5.0.0

`webstone webfetch run` automatically selects the recommended
`lexbench-web-fetch-v5.0.0-diting` parameter profile when its `diting` adapter
reads a registered v5.0.0 category-balanced input and the provider configuration
declares `expected_version: "0.18.5"`, without explicitly disabling
`uniform_native_parameters`. The registry binds exact dataset hashes rather than
a filename or display name. Other dataset editions, WebMainBench frozen runs,
and other Diting versions keep their existing defaults.

This recommendation defines uniform per-category MCP parameters for Diting
v0.18.5 (`diting mcp` over stdio JSON-RPC 2.0) with `auto_bypass_challenge: false`
across every category and zero per-URL hints. Complete options are recorded in
[`data/method-profiles.json`](data/method-profiles.json).

| Category | Tasks | MCP tool | Output | Completion | Category options |
| --- | ---: | --- | --- | --- | --- |
| `web` | 102 | `diting_fetch` | Markdown | `done` | `render_tier: auto`, `disable_css: true` |
| `dynamic` | 100 | `diting_fetch` | HTML | `domstable` | `render_tier: browser`, `layout: true`, 1920×6000, `wait_ms: 1500` |
| `risk_control` | 100 | `diting_fetch` | HTML | `domstable` | `render_tier: browser`, `disable_css: true`, 1920×12000, `wait_ms: 5000` |
| `document` | 10 | `diting_fetch` | Markdown | `done` | `render_tier: auto` (built-in PDF/DOCX extraction) |
| `web_media` | 17 | `diting_fetch` | HTML | `done` | `render_tier: browser`, `wait_ms: 1500` |
| `media_file` | 3 | `diting_download` | raw bytes | native default | temporary `DITING_DOWNLOAD_DIR`, path-contained file read |
| `challenge` | 100 | `diting_fetch` | HTML | `domstable` | `render_tier: browser`, `disable_css: true`, 1920×6000, `wait_ms: 3000` |
| `articles` | 100 | `diting_fetch` | HTML | `domstable` | `render_tier: browser`, `disable_css: true`, 1920×6000, `wait_ms: 1500` |

All `diting_fetch` categories set `timeout_ms: 42000`, `max_chars: 0`, and
`auto_bypass_challenge: false` within the shared 45-second caller deadline
(`max_bytes: 100000000`). The adapter classifies solely by declared `track` and
`task_kind`: `file` becomes `media_file`; other `image`/`video` tasks become
`web_media`; other tracks keep their names. URLs, expected answers, and observed
outcomes never select parameters.

## Run with the recommendation

Download a prebuilt single binary from the
[Diting v0.18.5 release](https://github.com/yinnho/diting/releases/tag/v0.18.5)
(or build from source with `cargo build --release -p diting-browser --features stealth,screenshot`)
and configure the provider:

```json
{
  "providers": {
    "diting": {
      "type": "diting",
      "engine": "diting",
      "binary": "/absolute/path/to/diting",
      "expected_version": "0.18.5",
      "expected_binary_sha256": "<sha256-of-your-binary>"
    }
  }
}
```

```sh
webstone webfetch run \
  --dataset /absolute/path/to/prepared/dataset.json \
  --provider-config /absolute/path/to/providers.json \
  --providers diting --content-scope main --score-scope main \
  --timeout 45 --max-failure-retries 1 \
  --output /absolute/path/to/new-run
```

## Change category parameters

Override individual categories under `category_options` in the `diting` provider
object; omitted categories retain the profile defaults. Set `parameter_profile`
to `"none"` to disable automatic recommendations, or to
`"lexbench-web-fetch-v5.0.0-diting"` to select it explicitly. Scripts, selectors,
`auto_bypass_challenge: true`, unknown categories, and unsupported keys are
rejected during validation before collection.
