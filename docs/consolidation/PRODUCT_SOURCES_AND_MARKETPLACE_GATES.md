# Product Sources and Marketplace Release Gates

Depot should display a useful product page without an internet connection. This proposal separates a product's local identity, its association with a public listing and the permission to retrieve or keep material from that listing. No provider is enabled by this plan.

## What can ship and when

**Phases 2–4 ship the local experience.** Define the record shape during identity consolidation. Parse existing manifests, descriptors, shortcuts and local documentation without making a network request. Build the gallery, contents, search and delivery flows from local evidence. A missing listing, an expired image or an offline marketplace cannot block a pack.

**Milestone M is optional after the core pilot gate.** First adapt Fab and the generic reader against synthetic responses. A parser can pass while its network path stays disabled. Next, consider at most two additional API candidates, Poly Haven for materials and models and Sketchfab for model metadata. Validate one at a time. Do not add a provider just to reach the limit. A team with enterprise access can prioritize a stock provider later. No commerce, acquisition, account scraping, bulk mirroring or third-party asset downloads.

## Provider decisions

These are engineering recommendations from public documentation checked on 25 December 2026. No account, API key, production entitlement or private agreement was tested. An unchecked capability stays off. Recheck the applicable terms and permissions at release and after any material change.

| Provider | Evidence and proposed disposition |
| - | - |
| Fab | [Legal index](https://www.fab.com/legal) and [terms entry](https://www.fab.com/terms-of-service). The full operative text and permission for Depot's existing listing and search calls could not be verified. Reuse local link parsing and mapping fixtures. Block live calls until a supported route and permitted uses are documented. |
| Generic product URL | Only for a source whose operator permits this exact automated read and intended use. Start with a controlled test domain. No universal public web fallback. A user-supplied URL, robots allowance or presence of structured data is insufficient. |
| Poly Haven | [API overview](https://polyhaven.com/our-api) and [API terms](https://github.com/Poly-Haven/Public-API/blob/master/ToS.md). Best first additional candidate for a documented metadata route. Identify Depot in the user agent, display source credit and verify current limits and artwork rules. Scope requests to a selected asset. |
| Sketchfab | [Data API v3](https://sketchfab.com/developers/data-api/v3) documents data access and search with endpoint-specific authentication. Validate current model fields, developer terms, retention, attribution and thumbnail rights first. Limit to metadata, with no model download integration. |
| Unity Asset Store | [Store terms](https://unity.com/legal/as-terms) restrict automated access. Use local package evidence and user-opened links. Require express authorization covering the proposed integration before any automated lookup. |
| Superhive | [Site terms](https://superhivemarket.com/policies/terms-of-service). No approved catalog integration established in this review. Keep local references and request provider confirmation of a supported method before any fetch. |
| BlenderKit / Blendkit | [User terms](https://www.blendkit.com/terms-and-conditions-2026/) restrict interface content reuse. Do not repurpose an editor integration. Require documented permission for catalog metadata, display and storage. |
| Envato Market | [API documentation](https://build.envato.com/api/) and [API terms](https://build.envato.com/terms/). Registered app and credentials required. Restrictions on harvesting, caching, six-hour freshness and paid applications complicate offline display. Defer until expiry and display rules are demonstrably met. This does not cover Elements. |
| Motion Array | [Terms of service](https://motionarray.com/terms-of-service/) restrict screen scraping. Local links only unless an authorized alternative is established. |
| CGTrader | [General terms](https://www.cgtrader.com/pages/terms-and-conditions) restrict mining and spidering. No generic fetch. Require an approved catalog agreement. |
| TurboSquid | [Terms of use](https://www.turbosquid.com/help/en/articles/9937512-terms-of-use) restrict extraction, indexing and caching. Do not automate site access. Preserve existing local product references. |
| Adobe Stock | [Business FAQ](https://developer.adobe.com/stock/docs/faq/stock-api-business-faq) and [application approval](https://developer.adobe.com/stock/docs/faq/16-app-approval). API access is limited to eligible enterprise customers and affiliates. Require entitlement, application approval and explicit display terms. |
| Storyblocks | [Developer portal](https://developer.storyblocks.com/about-us) distinguishes test keys from licensed production access. Defer until a production agreement covers catalog matching, retention and preview use. |
| Artlist | [Enterprise API](https://developer.artlist.io/use-cases), [authentication](https://developer.artlist.io/authentication) and [limits](https://developer.artlist.io/general-terms) describe a managed integration. Defer to an eligible customer agreement for metadata only. Exclude streaming, audio downloads and licensing operations. |

## One small provider contract

Use typed Python records in `services/enrichment.py` and an explicit map of approved operations. No dynamic discovery, provider-specific schema or new dependency. The same local product projection consumes all observations. Parsers receive only approved response bytes. The common client owns every outbound request, redirect, quota and credential.

| Function | Contract |
| - | - |
| `identify(reference)` | Pure local normalization. Return provider key, canonical public URL, optional product ID and recognition evidence. Unknown hosts remain references. |
| `lookup(reference, client)` | Return one normalized `ProductRecord`, `unavailable`, `denied`, `rate_limited` or `invalid`. Never substitute a title search on failure. |
| `search(public_title, public_publisher, client)` | Optional capability. Return at most five candidates with identifiers and reasons. Never attach a match or change catalog data. |
| `artwork` | `ProductRecord` may describe allowed gallery candidates. The existing media worker fetches only approved variants through the same client. No direct browser fetching, automatic redirects or hotlinks. |

**ProductRecord v1.** Include `schema_version`, `provider`, `provider_product_id`, `canonical_url`, `title`, `description`, creator credits and roles, original publisher, marketplace, categories, tags, listed compatibility with version range and evidence, release identifiers, labels and dates, listing license text or reference, permitted artwork descriptors, source URL, access method, `fetched_at` in UTC, `expires_at` and policy revision. A field observation records source, observed time, evidence and status. Artwork carries type, order, public reference, attribution, permitted operations and expiry. Use null for unknown scalar data, lists for multivalued fields and explicit partial coverage. Local item IDs, versions, inventories, rights, curation and manifests never come from a provider.

**Projection.** Choose a human override first, then a supported local fact, then a verified and unexpired listing value for a missing descriptive field, then a labeled inference. Keep competing claims accessible. Display marketed compatibility beside detected local evidence. An external release does not become an installed version. A listing license statement cannot establish ownership, export, AI use or production rights. Store provider tags as attributed suggestions, separate from user tags. Never copy time-limited content into a permanent field merely because a match was accepted.

## Association workflow

1. **Identify locally.** Parse `.url` and XML or binary `.webloc`, known product IDs, package manifests, descriptors and bounded read-only README or license text. Match exact allowed hosts and expected path patterns. Restrict document parsing to safe local text. Keep the source location private. Folder and publisher hints can support a suggestion. No lookup, link validation or artwork request during scan.

2. **Classify the association.** A unique exact provider and ID from a trusted product manifest, or a manager-confirmed binding, can be verified locally. A shortcut proves a link exists. A folder name, fuzzy title, copied marketing link or old `fab_search_match` is a suggestion. Compare provider, edition, publisher and application. Conflicting identifiers, multiple plausible products and renamed publishers require review. Do not merge products that share a listing.

3. **Offer optional search only when no explicit source resolves.** The manager chooses the product and approved provider, sees the exact outgoing public title and optional publisher, edits or cancels, then confirms. Remove format and release noise locally. Never derive a public payload directly from a raw path. Block restricted products regardless of operator choice. Require separate permission for searching. A failed lookup never authorizes a search.

4. **Review side by side.** Show local evidence, candidate listing ID, publisher, differing versions, confidence reasons and proposed changed fields. Allow Confirm, Reject, Replace and Unlink. Even the first search hit needs confirmation. Suppress the same rejected candidate until relevant evidence changes. Keep actor, timestamp and old decision. Recheck the selected ID before applying a lookup. Ignore a late response if the item, link, policy or association revision changed.

5. **Refresh only within consent.** Default to manual lookup. Recheck status on rename, redirect, deletion or conflicting ID. Mark stale and stop projecting unverifiable claims. Never delete the pack, clear manual changes or substitute another listing. A failed refresh retains only still-permitted, unexpired observations. Unlink or revoke removes dependent public fields, media, snippets and ranks as policy requires.

## Authorization and transport

**Two permissions must intersect.** Maintain a reviewed capability record per provider with documentation URL, review date, deployment class, authentication, allowed endpoints and origins, fields, rate limits, retention, attribution, artwork rules and expiry. Separately require an enabled deployment, a manager's library and provider selection, a named product or approved batch and operation consent. Lookup, title search, artwork and refresh default off independently. Existing Enrich settings never opt anyone in. A generic reader cannot override a provider denial. Agent search and normal browsing trigger no public calls.

**Allow only public fields.** Pass a sanitized product ID or canonical public URL for lookup. For a search pass only the two approved strings. Exclude original files, local previews, paths, folder names, internal identifiers, notes, restricted data, documents, manifest contents, credentials from source URLs and inference output. Keep dedicated API credentials server-side. Log operation, internal job reference, outcome, counts and time without a payload or secret. Apply eligibility before queueing, before each attempt and redirect, before publishing and on each display.

**Generic reader.** Allow exact reviewed HTTPS origins and product routes only. Validate every destination, reject local, private and link-local addresses, URL credentials, tokens and unsafe schemes. Prevent cross-origin redirect and DNS changes from bypassing policy. No cookies, login, script execution, arbitrary HTML scraping or linked-page crawl. Bound the response to 1 MiB decoded, two redirects and a ten-second timeout. Parse static JSON-LD Product and explicitly permitted Open Graph fields only. Treat markup as untrusted plain data. Reject ambiguity and unsupported content. Artwork needs independent origin and use approval.

**Jobs and retention.** Reuse `BackgroundJob` and the existing HTTP and preview cache infrastructure. Deduplicate by item, provider, association revision, operation and policy. Start with one concurrent request per provider and at most one request every five seconds across all jobs, subject to stricter provider limits. Respect Retry-After, allow at most two delayed transient retries, pause on challenged access or authorization failure and never switch to another route. Expire or remove data and derived copies at the earliest applicable deadline, including search projections and caches. Ensure backup retention is permitted or exclude provider content. A missing cache entry becomes a local fallback.

## Provider admission test

Require a dated evidence record and a tested kill switch before enabling even one operation. Exercise captured synthetic responses with intercepted transports first. For an authorized live validation use a preapproved public test ID and no library data. Verify a successful response, actual allowed fields, attribution, credential handling, request counters, purge timing, offline fallback and UI behavior. Record unverified operations as disabled. Recheck before each additional provider or change of use. A provider that fails this gate stays link-only without holding up the local release.
