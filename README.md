# Website to APK GUI (Windows)

1. Extract ZIP to a folder writable by the current user.
2. Double-click `start-gui.bat`. Python 3.12 is installed through winget if missing.
3. The browser opens the local GUI. Enter the website URL, app name and ID; then Build.
4. First build automatically downloads JDK 17, Android SDK command-line tools, Android platform 36, build-tools 35.0.0, and platform-tools. Gradle downloads its distribution/dependencies.

Internet access is required and installation can take a while. Automatic downloads are stored under `output/toolchain/`. This cannot guarantee zero errors on every computer: blocked internet, proxy/firewall, antivirus, disk space, OS policy, or upstream outages can interrupt setup. Errors are reported in build log rather than silently ignored.

Output: APK files in `output/`; saved projects in `output/projects/`; build workspace in `output/build-workspace/`. Form fields and checkbox draft use browser local storage.

Custom blocking works like uBlock Origin, natively (`src/java/FilterEngine.java`):

- **Filter box** (one per line, uBO syntax). Network: `||example.com^` (host + subdomains), `||example.com/ads/`, `|https://x.com/a.js|`, `/regex/`, `*` and `^` wildcards, `@@...` exceptions (always win), options `$third-party`, `$~third-party`, `$domain=a.com|~b.com`, `$script`, `$image`, `$stylesheet`, `$subdocument`, `$xmlhttprequest`, `$media`, `$font`, `$ping`, `$object`, `$other`, `$document`, `$all`, `$match-case`. Cosmetic: `##.selector`, `example.com,~www.example.com##.selector`, `#@#.selector` (exception), `:has-text(text or /re/)`, `:upward(n or selector)`, `:remove()`, `:style(css)`. Lines using anything else (scriptlets, `redirect=`, `removeparam`, `csp`, ...) are skipped, never half-applied. `! comment` lines are ignored.
- **Old plain rules** still work: `example.com` (host + subdomains), `https://example.com/ads/*`, `*.example.com`.
- **HTML element block:** paste outerHTML from DevTools; it is converted at build time into a scoped `site##selector` cosmetic filter (every class and the href/src prefix must match). Elements are hidden, not removed, and only on the main site's domain.
- Cosmetic filters hide with `display:none!important`, exactly like uBO, and nothing is hidden unless a filter names it. Images, iframes, embeds, objects, video and audio whose request was blocked are collapsed too (uBO's collapser). Links are never touched.
- The page-side script (`src/blocker.js.tpl`) is compiled into `NativeBlocker.java` and registered as a document-start script, so it runs in every page and frame; it asks the native engine for the rules through a small bridge.
- Request types come from `Sec-Fetch-Dest`, then `Accept` and the file extension. A request whose type cannot be told is "other", and a filter with explicit type options never matches it (no false blocks).

Settings autosave to `output/projects/<project-id>/project.json`; use the **Save project settings** button for an immediate save. Building also saves the project.

**The blocker is compiled into the app's native code** (`NativeBlocker.java`, generated at build time from `src/blocker.js.tpl` and your rules; no asset or userscript file). It is registered with the WebView as a document-start script, so it runs in every page and frame, and is re-injected on page start, page finish and route changes.

**URL rules also clean the page:** besides stopping the request, the app removes every element that points at a blocked URL (`iframe`, `img`, `script`, `a`, `video`, CSS `background-image`, …), collapses the empty ad slot left behind, and keeps doing so for elements inserted later. Pasted HTML with no attribute on its outer wrapper is matched through its first descendant that has a stable `href`/`src`/class/ID, and the whole wrapper is removed.

External script (and iframe) URLs found inside a pasted HTML snippet are also added to the native request-block list, so the network request is stopped as well as its containing element being removed.


## Elements to remove (customHideHtml) — re-applied on every URL change

The **HTML of elements to remove** box (`outerHTML` blocks or CSS selectors, one per line) is compiled into `NativeBlocker.java` and resolved **inside the page**, not only at build time. The logic matches DOM Block Remover: selector candidates are generated from the HTML block (`tag#id`, `#id`, `tag.class`, `.class`, `data-*`/`aria-*`/`role`, `href`/`src` prefix), the first candidate that matches the page at that moment is used, and every matching element is removed. The sweep is repeated on: page load, DOM mutations, `pushState`/`replaceState`, `popstate`, `hashchange`, `pageshow`, the Navigation API, and `location.href` changes (400 ms polling), plus several follow-up sweeps (up to ~5 s) for late-rendered pages. Unlike the manual tool, plain `tag` / `tag.firstClass` fallbacks are not generated, so unrelated elements are not removed on pages that do not contain the pasted block.

**v4.1 note:** selector candidates are now generated at build time and embedded as data (no HTML parsing in the page, safe for CSP/Trusted Types), and the remover module is standalone (it depends on neither the native bridge nor the scriptlets bundle). `scriptlets-bundle.js` previously contained a SyntaxError (`const ArglistParser = ArglistParser;`) that made the whole blocker script fail to load; this is fixed, and the bundle is now injected separately from the blocker. To debug: enable `DebugWebView`, then watch the `[w2a-remover] removed N @ URL` log in chrome://inspect.

## App icon

In the GUI (section **1 · Basics**) the icon can be chosen from 32 built-in icons (Globe, Home, Star, Heart, Shopping, Video, Chat, Email, Music, Book, Bolt, Shield, Cloud, Location, Profile, Search, Camera, Phone, Game, Cafe, Gift, Lock, Notification, Work, Calendar, Folder, Chart, Car, Sun, Headphone, Wi-Fi, Photo) or uploaded as your own PNG. Built-in icons are rendered automatically to a 512×512 PNG, so no extra files are needed. The "Remove icon" link restores the default icon.

## Managing projects

The **Projects** card at the top of the sidebar lists every saved project. Click a project to open it in the form; click **⬇ APK** to download its last build; click the trash icon on a row to delete that project. Deleting asks for confirmation on the row itself and removes `output/projects/<project-id>/` together with the built `output/<project-id>.apk`. Projects cannot be opened or deleted while a build is running. If the deleted project is the one open in the form, the form is reset and its browser draft is cleared so autosave cannot re-create it. **+ New** starts an empty project.

## Custom DNS (DNS-over-HTTPS)

The **Use custom DNS** option (Advanced settings) makes the app look up site addresses through an encrypted DNS server (DoH) instead of the network's DNS. How it works: the app runs a small proxy on `127.0.0.1` and points the WebView at it; the proxy asks the DoH server for the IP address and then forwards the HTTPS traffic unchanged.

- `customDnsEnabled = true` turns it on (off by default; existing behavior is unchanged).
- `customDns` accepts `system` (use the phone's default DNS / Private DNS, no proxy), `cloudflare`, `adguard`, `google`, `quad9`, a hostname such as `dns.google` (well-known names are mapped to their IP addresses, other hosts are used as `https://host/dns-query`), or a full DoH address starting with `https://`. An IP-based address (for example `https://1.1.1.1/dns-query`) is recommended because it does not need the system DNS to be found.
- If the DoH server is unreachable, slow, answers "domain does not exist", or the given address cannot be reached, the app immediately falls back to the phone's default DNS (including Private DNS). A failing DoH server is skipped for 60 seconds so pages do not wait long. If the WebView does not support proxy override, the option is ignored.
- It only helps when DNS is what is being blocked. IP blocks, and blocks based on the site name at the start of the HTTPS connection (SNI), still apply. Only WebView traffic is affected; file downloads and other apps keep using the system DNS.
