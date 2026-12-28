# Moli native Markdown

Webstone matches `native-markdown-moli` to Moli 1.1.37 and the
registered native execution settings. All engines receive the same global
[dataset selection](../../../docs/benchmarks.md#use-benchmark-inputs).
Changes to task order, file hashes and local paths do not affect this profile.

The [registry](data/method-profiles.json) contains the category defaults.
Use the [delivery contract](README.md#native-markdown-delivery) for body,
structure and resource answers. Original bytes are reserved for file tasks.
The harness verifies the binary and retains the effective request and response.

## Run with the recommendation

```json
{
  "providers": {
    "moli-webfetch": {
      "type": "moli_webfetch",
      "binary": "/absolute/path/to/moli",
      "expected_reported_version": "moli 1.1.37",
      "expected_binary_sha256": "<sha256-of-your-binary>"
    }
  }
}
```

```sh
webstone webfetch run \
  --dataset /absolute/path/to/prepared/dataset.json \
  --provider-config /absolute/path/to/providers.json \
  --providers moli-webfetch --content-scope main --score-scope main \
  --timeout 45 --max-failure-retries 0 --output /absolute/path/to/new-run
```

## Change category parameters

Set `native_arguments_by_category` in the provider configuration before
collection. Use only `web`, `dynamic`, `challenge`, `risk_control`, `articles`,
`document`, `web_media` and `media_file`. Keep Markdown output and the common
deadline. A profile change requires new collection for the changed categories.
