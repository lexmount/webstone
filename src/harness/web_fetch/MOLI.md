# Recommended Moli parameters for LexBench-Web-Fetch v5.0.0

`webstone webfetch run` automatically selects the recommended
`lexbench-web-fetch-v5.0.0-moli` parameter profile when its Moli adapter reads a
registered v5.0.0 category-balanced input and the provider configuration declares
`expected_reported_version: "moli 1.1.36"`, without explicitly disabling native
mode or complete diagnostic logs. The registry binds exact dataset
hashes, including the original input and its historical Main-content execution
copy, rather than a filename or dataset display name. Certified runs retain the
original source identity through preparation. Other dataset editions and Moli
versions keep their defaults. Other methods retain their native parameters;
when selected alongside this profile they share its caller deadline, as described
below. The repository's example configurations remain pinned to Moli 1.1.15 and
do not automatically receive this recommendation.

This recommendation builds on the eight native commands from the Moli v1.1.31
conservative reliability experiment. The `source` entry in
[`data/method-profiles.json`](data/method-profiles.json) identifies that experiment.
The current category arguments include follow-up changes tested on this benchmark.
Live results also depend on the binary, network, time and target sites.

| Category | Tasks | Output | Completion | Category options |
| --- | ---: | --- | --- | --- |
| `web` | 102 | HTML | done | mock, disable CSS and JS |
| `dynamic` | 100 | HTML | done | realtime, 1920×6000, frames, base, 6000 ms delay |
| `risk_control` | 100 | HTML | domstable | realtime, 1920×12000, disable CSS, frames, base, 5000 ms delay |
| `document` | 10 | native | done | fail with body |
| `web_media` | 17 | HTML | done | mock, frames, base, 1500 ms delay |
| `media_file` | 3 | native bytes | native default | native file delivery |
| `challenge` | 100 | HTML | domcontentloaded | mock, CSS enabled, frames, base, 5000 ms delay |
| `articles` | 100 | HTML | domcontentloaded | mock, disable CSS, frames, base, 1500 ms delay |

The `challenge` category keeps stylesheets enabled because some sites wait for
stylesheet loads before rendering content. Mock layout stays enabled.

All commands set `--timeout-ms 45000`, `--block-private-networks` and
`--log-level info`. All non-file categories also set `--fail-with-body`.
HTTP connect/transfer timers retain Moli defaults. When `--timeout` is omitted,
the shared caller deadline is 45 seconds for this profile, including other
methods selected in the same run. The existing retry
owner allows one failed-task retry by default, uses the same parameters and makes
the final physical call authoritative. Use `--timeout 45 --max-failure-retries 1`
to state the original protocol explicitly. Explicit caller options are retained
in run evidence; changing them constitutes a different protocol.

Dynamic pages can update continuously or insert content after a quiet interval.
The `dynamic` command starts a six-second delay when Moli reaches `done`. The delay
counts toward the caller deadline and adds time even on pages that finish early.

The Moli adapter classifies by declared `track` and `task_kind`: `file` becomes
`media_file`; other image/video tasks become `web_media`; other tracks retain
their names. One argument list applies to every task in a category. URLs,
expected answers and observed outcomes do not select parameters.

## Run with the recommendation

Prepare the public inputs and your approved matching reference copy through the
[existing dataset workflow](../../../docs/benchmarks.md#use-benchmark-inputs).
To reproduce the original experiment, select Main content and copy
`provider_defaults.native_arguments_by_category` from the
[original command sets](https://github.com/lexmount/webstone/blob/b80425b1f036be9e0ca17a3c087bad626693108f/src/harness/web_fetch/data/method-profiles.json)
into the Moli provider as [category overrides](#change-category-parameters).
For the current recommendation, bind the actual binary in a provider configuration.

```json
{
  "providers": {
    "moli-webfetch": {
      "type": "moli_webfetch",
      "binary": "/absolute/path/to/moli",
      "expected_reported_version": "moli 1.1.36",
      "expected_binary_sha256": "<sha256-of-your-binary>"
    }
  }
}
```

The profile supplies native mode and category arguments. Binary identity, DNS
mode and native DNS-library preparation remain explicit environment settings;
see the [native browser routes](HEADLESS.md#native-browser-routes). The source
experiment used macOS and public DoH. Do not infer its complete environment from
the CLI arguments alone.

For an exact replay of the source experiment, use the
[historical runner and profile](https://github.com/lexmount/webstone/tree/b80425b1f036be9e0ca17a3c087bad626693108f/src/harness/web_fetch)
with the matching original binary. The current profile requires Moli 1.1.36.

```sh
webstone webfetch run \
  --dataset /absolute/path/to/prepared/dataset.json \
  --provider-config /absolute/path/to/providers.json \
  --providers moli-webfetch --content-scope main --score-scope main \
  --timeout 45 --max-failure-retries 1 \
  --output /absolute/path/to/new-run
```

Ordinary runs are diagnostic. Use the [existing certified workflow](README.md#certified-cohorts-and-report-builds)
for formal cohorts; its Main scope is carried in the prepared dataset. The
recommendation changes neither references nor certification requirements.
The pinned category-balanced input declares a media type for every task.
The original v5.0.0 input omitted the HTML declarations for the Stack Overflow
sorted-array question and the second JavaScript quotes page. For exact
reproduction of the original experiment, keep its prepared Main input and hash.
The public historical
[`prepare_dataset` implementation](https://github.com/lexmount/moli/blob/a0f6a509211b7fef4c3343c97ba401160d58f1a8/moli-benchmark/moli_benchmark/lexbench_web_fetch.py)
reconstructs that execution copy from the
[original input commit](https://huggingface.co/datasets/Lexmount/LexBench-Web-Fetch/tree/31fd629749024d2c44d10c00c45d56146af2a1d6).
Serialize its return value with `json.dumps(value, ensure_ascii=False, indent=2)`
and a trailing newline to reproduce the registered prepared-input hash. That
frozen helper is historical preparation code from the separate Moli proposal;
the Webstone run stage owns collection. Corrections to public task declarations must use the
[dataset proposal workflow](../../../docs/benchmarks.md#historical-bindings-and-new-revisions).
This profile does not infer missing input types or relax that gate.

## Change category parameters

The recommendation is editable. In the provider configuration, set
`native_arguments_by_category` for any categories to replace. Omitted categories
retain their recommended values. Each value is a complete native argument list,
starting with `fetch` and excluding the binary and URL. For example:

```json
{
  "native_arguments_by_category": {
    "articles": [
      "fetch", "--dump", "html", "--wait-until", "domcontentloaded",
      "--timeout-ms", "45000", "--fail-with-body", "--mock", "--disable-css",
      "--with-frames", "--with-base", "--delay-ms", "2500",
      "--block-private-networks", "--log-level", "info"
    ]
  }
}
```

Put this field inside the `moli-webfetch` provider object. The example changes
only the articles delay, from 1500 to 2500 ms. Supported options cover native
HTML/Markdown output, completion, layout, viewport, resources, frames, base URLs,
timeouts and delays. Scripts, selectors, arbitrary positional arguments, unknown
categories, duplicate flags and conflicting layout modes are rejected. Native
mode remains required for these category lists. The list is authoritative over
global output, completion, network-blocking and log-level flags for that category.
Choose parameters before collection and keep each category uniform.

Set `parameter_profile` to `none` to disable automatic recommendations, or to
`lexbench-web-fetch-v5.0.0-moli` to explicitly select the profile for an execution
copy whose byte hash differs after local preparation. Explicit selection still
requires the declared Moli 1.1.36 identity and the profile's native/logging modes;
validation rejects incompatible settings before collection. The adapter also verifies the actual binary version and
SHA-256 against the configuration. Explicit provider fields
win over profile defaults; category dictionaries merge and argument arrays
replace as a unit. The selected profile ID/hash is saved in the run manifest;
effective category arguments, configuration hashes and physical command receipts
are frozen in the existing native route contract. Custom settings remain
visible and repeatable. Saved results are never retroactively changed.

This adds collection configuration and adapter support. Scorers, references,
acceptance rules, dataset pins and software versions are unchanged. New calls can
have different outcomes; follow the normal feature/minor release process when
releasing this functionality.
