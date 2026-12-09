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
7. **Callers:** `download.py` and the repodata fetchers need to move to
   `get_client()`.
8. **Changelog:** add a `releases/news/` entry once the change is visible to
   users.
