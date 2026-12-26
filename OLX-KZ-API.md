# OLX.kz listing API

Observed December 2026. Search, metadata and offer detail accepted unauthenticated requests. Examples and ranges describe tested behavior, without guarantees of completeness or stability.

Append REST paths to `https://www.olx.kz/api/v1`, retaining `/api/v1`. A leading slash in a URL resolver can discard that prefix. Percent-encode query keys and values once.

## Listing search

`GET /offers/` — tested request for used items with price bounds

```text
https://www.olx.kz/api/v1/offers/?category_id=38&filter_enum_state%5B0%5D=used&filter_float_price%3Afrom=10000&filter_float_price%3Ato=50000&limit=2
```

Response excerpt with illustrative offer IDs and omitted fields

```json
{
  "data": [{
    "id": 123456,
    "category": {"id": 458},
    "params": [
      {"key":"price","type":"price","value":{"value":30000,"currency":"KZT","previous_value":null}},
      {"key":"state","type":"select","value":{"key":"used"}}
    ]
  }, {"id":123457,"category":{"id":78}}],
  "metadata": {"source":{"organic":[0,1]}},
  "links": {"next":{"href":"https://www.olx.kz/api/v1/offers?category_id=38&filter_enum_state%5B0%5D=used&filter_float_price%3Afrom=10000&filter_float_price%3Ato=50000&limit=2&offset=2"}}
}
```

| Query parameter | Observed behavior |
|---|---|
| `query` | Text search. Terms can appear only in the description, including incidental mentions. |
| `category_id` | Included descendant categories in tested searches. |
| `region_id`, `city_id`, `district_id` | Geographic filters. |
| `distance` | Radius in km with `city_id`. Tested 0, 5, 7, 10, 25. Zero matched omission in tests. Full range unknown. |
| `owner_type` | `business` or `private`. |
| `user_id` | Seller ID. |
| `photos` | `0` without photos, `1` with photos. Omission allowed both. |
| `filter_float_{key}:from`, `filter_float_{key}:to` | Inclusive numeric bounds in tests. Price ranges can exclude exchange offers. |
| `filter_enum_{key}[0]`, `filter_enum_{key}[1]` | Indexed selections matched either value in tests. |
| `sort_by` | `relevance:desc`, `created_at:desc`, `filter_float_price:asc`, `filter_float_price:desc`. |
| `limit`, `offset` | Requested page size (0–50) and starting offset (0–1000). |
| `last_seen_id` | Search marker affecting result composition and `metadata.new`. |

With no parameters, the organic ID order matched both `limit=40&offset=0` and `sort_by=relevance:desc` in a comparison. Defaults for other searches are unverified. `created_at:desc` did not strictly order rows by `created_time`. Misspellings may yield `metadata.search_suggestion.changes` and a suggestion URL.

`GET /offers/metadata/filters` returns a map of filter names to definition arrays in `data`. Definitions include `type`, `label`, `unit`, `scope`, `values` and `options`. Some fields are nullable. `options[].categories` lists applicable category IDs.

- `data.filter_enum_state[].values[].value` supplies codes such as `used` and `new` for `filter_enum_state[0]` and `filter_enum_state[1]`. Labels are display text.
- `filter_float_price` takes `:from` and `:to` suffixes. `filter_enum_distance` describes an item attribute unrelated to geographic `distance`.

### Marker semantics

`metadata.new`, when present, contained **zero-based indices into the current response’s `data` array** for rows with `id > last_seen_id`. Rows at or below the marker still appeared, including previously unseen offers. Restricting results to `metadata.new` missed listings. Searches with and without the marker each returned IDs absent from the other. No chronological cutoff or pagination guarantee was established. The website’s `min_id` had no observed filtering effect on `GET /offers/`.

### Pagination and placement

- `links.next.href` is optional. The offset can advance by less than `limit`. A missing next link did not always mean exhaustion. The maximum observed starting offset of 1,000 does not cap the number of returned rows at 1,000. A request at that offset returned 50 rows. No method was verified to enumerate arbitrary result sets exhaustively.
- `metadata.source.promoted` and `metadata.source.organic` contain zero-based indices into `data`. Other metadata included `metadata.promoted` and `metadata.adverts`. Placement is distinct from offer fields `promotion` and `business`.
- Promoted placements can increase page length beyond `limit`. IDs can repeat within and across pages. Some IDs appeared only in promoted positions.
- Later pages included recently created offers absent from the first page. Different scopes and sort orders exposed additional IDs. Absence from results does not establish removal.

### Counts and facets

- `GET /offers/` exposes `metadata.total_elements` and `metadata.visible_total_count`. With positive limits both could be capped at 1,000. With `GET /offers/?limit=0`, `data` was empty and `visible_total_count` exceeded 1,000 while `total_elements` stayed at 1,000 in a broad search.
- `GET /offers/metadata/search/` exposes `data.total_count` and `data.visible_total_count`. They matched the corresponding zero-limit counts in tests. Exact, uncapped totals are unverified.
- `metadata.search_id` can remain stable across requests. Neither identical search IDs nor equal counts establish a snapshot or identical offer sets.
- On the metadata endpoint, `facets` accepts a JSON array such as `[{"field":"region","limit":2}]` before URL encoding. Response shape with illustrative numbers — `{"data":{"facets":{"region":[{"id":1,"count":42}]}}}`. Fields observed were `region`, `city`, `district` and `category`. Buckets can be truncated, parent and child categories overlap, and direct filtered counts can differ.

## Offer fields

`GET /offers/{offer_id}/` returns one offer in `data`. These fields also appeared in search `data[]`. Field availability varies. Optional values may be null or absent.

- Integer `id` and `category.id`, boolean `business`, strings `title`, `description`, `url`, `status`, `offer_type`, objects `location` and `promotion`, and `photos[]` with image IDs and links.
- `created_time`, `last_refresh_time`, `valid_to_time` and nullable `pushup_time` use ISO 8601 timestamps when populated. Observed strings include UTC offsets, e.g. `2026-12-23T06:15:25+05:00`. No fixed timezone is established. Creation and first public visibility can differ.
- Search and detail expose price through the `params[]` entry with `key=price`. Its `value` object can include numeric `value`, string `currency` and `type`, and nullable `previous_value`. Missing amounts differ from zero. Currency may be absent. Previous and current amounts can coincide. No change timestamp or complete price history was observed. A refresh alone cannot establish a price change.

## Categories and locations

| REST endpoint | Observed response |
|---|---|
| `GET /offers/metadata/search-categories/` | `data.categories[]` and `data.total_count`. Some tree nodes were absent. |
| `GET /geo-encoder/regions/` | `data[]` with integer `id`, strings `name` and `normalized_name`. |
| `GET /geo-encoder/regions/{id}/cities/` | `data[]` with `id`, `name`, `normalized_name`, numeric `latitude` and `longitude`, boolean `has_districts`. |
| `GET /geo-encoder/cities/{id}/districts/` | `data[]` with `id`, `city_id`, `name`, `latitude` and `longitude`. |
| `GET /friendly-links/query-params/{slug}/` | Search parameters for some website slugs. |

Larger city `limit` values returned more records. Neither `page` nor `offset` reliably advanced the city list. Coverage is unknown.

### GraphQL category lookup

`POST https://production-graphql.eu-sharedservices.olxcdn.com/graphql` with headers `Content-Type: application/json` and `Site: olxkz`.

```json
{"query":"{ categories { id name parent_id } }"}
```

Root categories had `parent_id` equal to `0`. Changing `Accept-Language` between `ru` and `kk` changed labels while preserving IDs. A tested listing query failed validation on this gateway.

## Account APIs

- Signed-in `GET /users/me/observed-searches/` returned saved parameters, counts and `last_seen_id`. Sampled records contained no matching offer IDs. Marker advancement and live delivery remain unverified.
- The [Partner API](https://developer.olx.kz/docs/faq) limits advert management to accounts that authorized the app. Marketplace-wide access was not established.

## Errors and limits

HTTP 400 responses can include parameter validation details. Missing offers returned 404. Some unavailable listing URLs returned 410. Rate thresholds, HTTP 429 behavior and support for `Retry-After` are unverified.
