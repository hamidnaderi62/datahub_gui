# Public catalog API

The catalog API is a read-only JSON interface for partner websites. It lives in
`datahub_gui`, where dataset and model catalog records are stored. It does not
replace the signed `/api/v1/external-imports` endpoints used by `datahub_api`.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/public/v1/datasets/` | List published datasets |
| GET | `/api/public/v1/datasets/{id}/` | Read one published dataset |
| GET | `/api/public/v1/models/` | List published models |
| GET | `/api/public/v1/models/{id}/` | Read one published model |

Dataset results require both a published dataset and a published version.
Model results require a published model and at least one approved version.
The integer `id` is the stable DataHub database ID and is unique within its
catalog type.

## List parameters

Both list endpoints accept:

| Parameter | Meaning | Example |
| --- | --- | --- |
| `page` | 1-based page number; default `1` | `page=2` |
| `page_size` | Results per page; default `20`, maximum `100` | `page_size=50` |
| `search` | Case-insensitive search in the catalog metadata | `search=health` |
| `provider` | `datahub`, `huggingface`, or `kaggle` | `provider=huggingface` |
| `task` | Task filter; dataset task text uses contains matching, model task uses exact matching | `task=text-generation` |
| `updated_since` | Exclusive RFC 3339/ISO 8601 timestamp with timezone | `updated_since=2026-12-17T10:30:00Z` |

Invalid values return a JSON `error` object and an appropriate 4xx status.
List responses use this envelope:

```json
{
  "api_version": "v1",
  "count": 1,
  "next": null,
  "previous": null,
  "results": []
}
```

Detail responses use `{"api_version":"v1","data":{...}}`. Each result
includes a numeric stable `id`, `name`, `description`, `tags`, `license`,
`provider`, `source`, `updated_at`, and absolute `detail_url`. Dataset results
also include `format`, `language`, `tasks`, the latest published version, and
an `access` summary. Both catalog types include `price`, `total_size_bytes`,
and `file_count` in list and detail results. Model details include approved versions and hosted file
metadata. File metadata never includes an S3 bucket or object key and does not
grant access to file contents.

Dataset access types are `free`, `request`, and `paid`. Marketplace listings
include price in minor currency units plus the currency code. Legacy paid
dataset records may have an amount but no currency in their stored schema; for
those records `price` is `{ "legacy_price": "12.50", "currency": null }`.
For an active paid listing, `price` is `{ "amount_minor": 1250, "currency": "USD" }`.
For free or request-only datasets, `price` is `null`. Models currently have no
pricing schema, so model `price` defaults to the numeric value `0`. The existing dataset `access`
summary remains available for clients that need the access type.

`total_size_bytes` and `file_count` are non-negative integers describing files
hosted by DataHub, not the size of the upstream repository. Dataset totals use
only published **source** files in the latest published version; previews,
reports, derived assets, and older versions are excluded. Model totals use
hosted artifacts across approved versions; unhosted or pending artifacts are
excluded. A zero total means there are no qualifying hosted files.

Responses include an ETag and `Cache-Control: public, max-age=60`. Send the
ETag in `If-None-Match` to receive `304 Not Modified` when the response has not
changed.

## Incremental synchronization

`updated_since` filters on the catalog record's `updated_at` timestamp and is
exclusive (`updated_at > updated_since`). Dataset metadata saves update this
timestamp, including calls that use Django's `save(update_fields=...)`.

The current API returns only records that are published at request time, so an
unpublished or deleted record will disappear from list results instead of
being returned as a tombstone. Partner sites should periodically reconcile a
full paginated catalog snapshot. A future change feed can provide explicit
unpublish/delete events for fully incremental synchronization.

The endpoints are public and read-only. Keep file downloads behind DataHub's
existing authentication, request-approval, and marketplace entitlement checks.
