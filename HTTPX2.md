# httpx2 session for conda (draft)

A draft replacement for the requests-based `CondaSession` in
`conda/gateways/connection/session.py`, built on
[httpx2](https://github.com/pydantic/httpx2), pydantic's fork of httpx.
Channel configuration is turned into URL routes once, when the client is built,
so sending a request never has to resolve a channel.

Nothing in conda uses it yet; the existing session is unchanged. Everything
needed lives in conda's own tree. The `conda-httpx` prototype is not used or
depended on, and can be retired once conda's callers move to `get_client()`.

## Files

- `conda/_private/httpx_session.py`: the implementation.
- `tests/_private/test_httpx_session.py`: 40 tests.

The module is under `conda/_private/`, which has no stability guarantees. Its
users are conda's own modules. A public entry point can be added later if
plugins or other packages need one.

## Why

The current code works out a channel's settings on every request:

- `get_session(url)` matches `channel_settings` against each URL and calls
  `Channel.from_url()` to get the channel name. Sessions are cached per auth
  handler and channel, per thread.
- `CondaHttpAuth` reads netrc and anaconda.org tokens on every request.

The draft does that work once and keeps a single client for the whole process.

## Design decisions

| Question | Decision |
| --- | --- |
| What is computed ahead of time | A table mapping URL prefixes to auth. No new tokens in URLs. |
| Auth handler plugins | Created once per route and called on every request, so they can refresh tokens. |
| Number of clients | One `httpx2.Client`, which looks up the route for each request. |
| Proxies, TLS, timeouts | Set when the client is built. |
| Config changes | Call `clear_client()`; nothing is invalidated automatically. |
| Location | conda core, under `conda/_private/`; no dependency on `conda-httpx`. |

## How it works

- **`UrlParts`** splits a URL into the parts used for comparison. It removes any
  `/t/<token>` segment, lower-cases the scheme and host, and drops default ports
  (`:443` for https, `:80` for http).
- **`build_routes(channel_settings, get_auth_handler)`** turns each setting into
  routes:
  - A channel name such as `defaults` is expanded to its base URLs with
    `Channel`. This is the only place `Channel` is used.
  - A URL becomes an exact prefix. It matches when the scheme, host and port are
    the same and the request path is the same or continues past a `/`.
  - A URL containing `*`, `?` or `[` becomes a glob matched against host and
    path. The scheme must still be the same. IPv6 brackets such as `[::1]` are
    not treated as globs.
  - If several settings match, the last one wins, as in `get_session`.
- **`find_route(routes, url)`** only compares strings and never creates a
  `Channel`. A test checks this.
- **`StaticCredentials`** reads netrc and anaconda.org tokens once. Tokens are
  still added to the URL path (`/t/<token>`), the same as `CondaHttpAuth`, so
  servers see the same requests.
- **`CondaRoutingAuth`** is the `httpx2.Auth` that picks auth for each request:
  - Route with a plugin auth handler: the handler is called with a small adapter
    that looks like a requests `PreparedRequest` (`url`, `headers`,
    `register_hook`). Response hooks run after the response arrives.
  - Otherwise: the anaconda.org token is added, then Basic auth from the URL's
    own credentials or netrc.
- **`CondaHttpxClient`** adds headers from the request-header plugins
  (`get_cached_session_headers` and `get_cached_request_headers`). They are
  checked with the existing `_validate_plugin_headers`. Headers passed by the
  caller take precedence.
- **`build_client()`** creates the client from `context`:
  - TLS from `ssl_verify` (`truststore`, a CA file or directory, `false`, or
    certifi by default), plus client certificates.
  - Proxies from `proxy_servers`, each mounted on its own transport.
  - The User-Agent, connect and read timeouts, and `remote_max_retries`.
  - In offline mode, a transport that raises `OfflineError`.
  - `build_client(transport=...)` swaps in one transport for everything,
    keeping conda's auth, plugin headers and User-Agent. This replaces
    `conda_httpx.get_client(transport=...)`.
- **`get_client()` / `clear_client()`** keep one client per process. Clearing
  closes it and the next `get_client()` builds a new one.

## Tests

The URL matching cases are copied from `test_get_session_with_url_pattern` and
the file-URL tests in `tests/gateways/test_connection.py`. Added cases:

- an explicit default port (`:443`)
- a path that only shares a prefix (`pkgs/main-extra` vs `pkgs/main`)
- a request URL that already contains a token
- an IPv6 host

Other tests cover: last setting wins, plugin handlers called on every request,
response hooks, netrc, token insertion (including a look-alike host), plugin
header merging and rejection, offline mode, client caching, and a full
`build_client(transport=...)` run where a channel's auth handler adds
`Authorization` and raises on 403 (the case `conda-httpx`'s `test_client`
covered with anaconda-auth).

The tests use `httpx2.MockTransport` and don't need a network.

Run them with:

```
PYTHONPATH=$PWD ../../devoonv/bin/python -m pytest \
  tests/_private/test_httpx_session.py --noconftest -c /dev/null --rootdir .
```

The repo's normal setup doesn't work in this env: `conftest.py` needs
`xprocess`, and `pyproject.toml` passes pytest-cov options that aren't
installed.

## httpx2 notes

- Its API is the same as httpx 0.28.1 apart from the names (`import httpx2`,
  `httpcore2`).
- It needs Python 3.11 or newer, which matches conda's `requires-python`.
- Since 2.3.0 it checks certificates against the operating system's trust store
  by default. `build_ssl_context` always builds its own context, so conda still
  uses certifi for `ssl_verify: true`. Using httpx2's default instead is an
  option.
- Since 2.18.0 it drops `Proxy-Authorization` on redirects to a different
  origin.
- Its default User-Agent is `python-httpx2/<version>`. `build_client` replaces
  it with `context.user_agent`.

## Async client and sharded repodata

The `httpx2` shard traversal strategy fetches sharded repodata with httpx2.
Use it with `build_repodata_subset(..., algorithm="httpx2")` or
`RepodataSubset.reachable(..., strategy="httpx2")`. The default strategy
(`pipelined`, using requests) is unchanged.

Files:

- `conda/_private/httpx_session.py`:
  - `CondaAsyncHttpxClient` and `build_async_client()`;
  - `origin_of()`;
  - `ProtocolRegistry` / `protocol_registry`;
  - `httpx_http_errors()`.
- `conda/_private/shards/limits.py`: `OriginLimiter`.
- `conda/_private/shards/subset_httpx2.py`: `network_fetch_thread_httpx2`.
- `conda/_private/shards/shards.py`: `_repodata_shards(..., use_httpx2=True)`,
  passed through `fetch_shards_index` and `fetch_channels(use_httpx2=...)`.
- Tests:
  - `tests/shards/test_limits.py`;
  - `tests/shards/test_subset_httpx2.py`;
  - new cases in `tests/_private/test_httpx_session.py`.

How it works:

- **Index fetch.** `repodata_shards.msgpack.zst` is fetched with the
  process-wide sync client (`get_client()`). Cache, ETag and fallback handling
  stay as they were. The response's `http_version` is recorded per origin in
  `protocol_registry`. Indexes served from the disk cache make no request and
  record nothing.
- **Shard fetch.** One thread runs `asyncio.run()` with a
  `build_async_client()`. Batches arrive from `in_queue` through a one-thread
  executor. Each shard becomes a task, so new dependencies are requested while
  others are still in flight. Decoded shards go to `shard_out_queue` and raw
  shards to the cache, the same as `network_fetch_thread`. The first error
  cancels the remaining tasks and is passed to the traversal.
- **Clients.** `build_client()` and `build_async_client()` enable HTTP/2
  (ALPN) when `h2` is installed. Pass `http2=False` to turn it off. An async
  client belongs to its event loop, so it is created per worker run and not
  cached.

### Concurrency limits for HTTP/1.1 and HTTP/2

httpcore2's pool only has global limits (`max_connections`). It has no limit
per host and doesn't care about the protocol. `OriginLimiter` limits
in-flight requests per origin (scheme, host, non-default port, without the
token):

| Origin protocol | In-flight limit |
| --- | --- |
| unknown | 1 (probe) |
| HTTP/1.1 | `h1_limit` = `_shards_connections()` (default 10, or `repodata_threads`) |
| HTTP/2 | `h2_limit` = `h1_limit * 10` (default 100) |

- An unknown origin gets a single probe request. httpcore2 opens a new
  connection for every request made while a handshake is still pending, so a
  burst against an HTTP/2 server would open many connections that are then
  thrown away.
- When the probe responds, its `http_version` raises the origin's limit. A
  failed probe changes nothing, and the next request probes again. The limit
  only goes up.
- Origins already in `protocol_registry`, usually from the index fetch, skip
  the probe. Shards served from a different origin (`shards_base_url`) are
  probed separately.
- The pool is sized at `h1_limit * number of origins`, so the limiter decides
  concurrency, not the pool. On HTTP/2, most of those requests share one
  connection, up to the server's `SETTINGS_MAX_CONCURRENT_STREAMS`. httpcore2
  queues streams beyond that.
- Requests through an HTTP proxy usually come back as HTTP/1.1 and get the
  HTTP/1.1 limit automatically.

### Errors

`httpx_http_errors(url, repodata_fn=None)` maps httpx2 exceptions to the conda
exceptions the requests code raises:

| httpx2 exception | conda exception |
| --- | --- |
| `HTTPStatusError` | `CondaHTTPError`, with help text from `download.http_error_help_message`, now shared with `download_http_errors` |
| `HTTPStatusError` 404 with `repodata_fn` set | `RepodataIsEmpty` / `UnavailableInvalidChannel` |
| `ProxyError` | `ProxyError` |
| SSL failures | `CondaSSLError` |
| other `TransportError` | `CondaHTTPError` |

`err._caused_by.response.status_code` works the same as with requests, so
`fetch_shards_index` still marks shards as unsupported on most 4xx responses.

### Limitations

- Sharded channels must be http(s); other schemes raise `ValueError`.
  Non-sharded (`ShardLike`) channels are allowed alongside them. They are
  served from memory and never reach the worker; a stray `NodeId` for one
  raises `TypeError`.
- Auth handler plugins are synchronous and run on the event loop thread, so a
  slow token refresh stalls fetching.
- The limiter keys on the request origin. After a redirect to a CDN, the
  version recorded is the one from the final response.
- Retries only cover connection failures (see below).

Quick check against conda-forge (`python`, `numpy`; osx-arm64 + noarch; cold
cache): conda.anaconda.org negotiates HTTP/2. `httpx2` took 1.1 s and
`pipelined` 1.3 s, with identical subsets. That is one run each, not a
benchmark.

## Before this can replace `CondaSession`

1. **Dependency:** add `httpx2` to `pyproject.toml` and the recipe.
2. **Retries:** httpx2 only retries failed connections. The current code also
   retries HTTP 413, 429 and 5xx responses with backoff
   (`remote_backoff_factor`). This needs a custom transport.
3. **Other schemes:** there are no transports for `file://`, `ftp://` or
   `s3://` yet.
4. **Proxy login:** the username/password prompt for 407 responses
   (`CondaHttpAuth.handle_407`) isn't ported. Credentials have to be in the
   proxy URL.
5. **Proxy keys:** requests-style keys such as `http://host` are passed straight
   to httpx2 `mounts`, which match slightly differently. There are no proxy
   tests yet.
6. **Plugin interface:** handlers get an adapter that imitates requests. An
   httpx2-native auth plugin interface should eventually replace it, with the
   adapter kept for older handlers.
7. **Callers:** `download.py` and the monolithic repodata fetchers need to move
   to `get_client()`. Sharded repodata can already use it through the
   `httpx2` strategy.
8. **Changelog:** add a `releases/news/` entry once the change is visible to
   users.
