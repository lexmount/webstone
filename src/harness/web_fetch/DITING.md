# Diting native Markdown

The [local CLI register](data/markdown-cli.json) selects Diting 0.22.0.
Webstone chooses the dataset for all entrants. Use the [same delivery
contract](README.md#native-markdown-delivery) for every category.

## Run the CLI comparison

```json
{
  "providers": {
    "diting": {
      "type": "markdown_cli",
      "engine": "diting",
      "binary": "/absolute/path/to/diting"
    }
  }
}
```

```sh
webstone webfetch run \
  --dataset /absolute/path/to/prepared/dataset.json \
  --provider-config /absolute/path/to/providers.json \
  --providers diting --content-scope main --score-scope main \
  --timeout 45 --max-failure-retries 0 --output /absolute/path/to/new-run
```

The [CLI comparison](data/markdown-cli.json) uses the original stdout of
`diting markdown URL` with a 45-second deadline. The browser tier waits for
DOM stability and another two seconds on dynamic and restricted pages.
Other web pages use the automatic tier without CSS. Both variants retain
the full document. Document body tasks use the default tier and extraction.

Original file downloads are unavailable through this CLI.
