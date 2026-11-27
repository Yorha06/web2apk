package com.myexample.webtoapk;

import android.content.Context;
import android.webkit.WebResourceResponse;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.regex.PatternSyntaxException;

final class FilterEngine {
    static final int T_DOC = 1, T_SUBDOC = 2, T_SCRIPT = 4, T_IMAGE = 8, T_STYLE = 16, T_XHR = 32,
        T_MEDIA = 64, T_FONT = 128, T_PING = 256, T_OBJECT = 512, T_OTHER = 1024, T_POPUP = 2048;
    private static final int T_EVERYTHING = 4095;
    private static final int T_ALL_BUT_DOC = T_EVERYTHING & ~T_DOC & ~T_POPUP;

    static final int EX_ELEMHIDE = 1, EX_GENERICHIDE = 2, EX_SPECIFICHIDE = 4;

    static final class EvalResult {
        final boolean blocked;
        final boolean allowed;
        final boolean important;
        final String redirectToken;
        final String modifiedUrl;
        final List<String> cspHeaders;
        final int pageExceptionFlags;

        EvalResult(boolean blocked, boolean allowed, boolean important, String redirectToken,
                   String modifiedUrl, List<String> cspHeaders, int pageExceptionFlags) {
            this.blocked = blocked;
            this.allowed = allowed;
            this.important = important;
            this.redirectToken = redirectToken;
            this.modifiedUrl = modifiedUrl;
            this.cspHeaders = cspHeaders;
            this.pageExceptionFlags = pageExceptionFlags;
        }
    }

    private static final class Net {
        Pattern re;
        String anchorHost;
        String literalNeedle;
        boolean allow;
        boolean important;
        boolean redirectRuleOnly;
        int mask = T_ALL_BUT_DOC;
        int party; // 0 any, 1 third-party, 2 first-party
        int exceptionFlags;
        String redirect;
        String removeParam;
        String urlSkip;
        String csp;
        List<String> domInc = Collections.emptyList(), domExc = Collections.emptyList();
        List<String> toInc = Collections.emptyList(), toExc = Collections.emptyList();
        List<String> denyAllow = Collections.emptyList();
    }

    private static final class Cosm {
        boolean exception;
        boolean custom;
        List<String> inc = Collections.emptyList(), exc = Collections.emptyList();
        String base;
        String style;
        List<String[]> ops;
    }

    private static final class ScriptletRule {
        boolean exception;
        List<String> inc = Collections.emptyList(), exc = Collections.emptyList();
        String name;
        List<String> args = Collections.emptyList();
    }

    private final Map<String, List<Net>> blockByHost = new HashMap<>(32768);
    private final List<Net> blockGeneric = new ArrayList<>(4096);
    private final Map<String, List<Net>> allowByHost = new HashMap<>(2048);
    private final List<Net> allowGeneric = new ArrayList<>(1024);

    private final Map<String, List<Cosm>> cosmByHost = new HashMap<>(8192);
    private final List<Cosm> cosmGeneric = new ArrayList<>(1024);
    private final Map<String, List<ScriptletRule>> scriptletByHost = new HashMap<>(4096);
    private final List<ScriptletRule> scriptletGeneric = new ArrayList<>(256);

    private volatile boolean bundledLoaded = false;
    private String genericCssChunks = "";
    private String scriptletsBundleCache;
    private PublicSuffixList psl;
    private RedirectResources redirects;

    FilterEngine(String customRules) {
        loadLines(customRules);
    }

    boolean hasBundledLists() {
        return bundledLoaded;
    }

    void attachContext(Context ctx, boolean loadBundledUbo) {
        if (ctx == null) return;
        this.psl = PublicSuffixList.get(ctx);
        this.redirects = RedirectResources.get(ctx);
        if (!loadBundledUbo || bundledLoaded) return;

        final String[] assetLists = {
            "ublock/lists/filters.min.txt",
            "ublock/lists/privacy.min.txt",
            "ublock/lists/badware.min.txt",
            "ublock/lists/quick-fixes.min.txt",
            "ublock/lists/unbreak.min.txt",
            "ublock/lists/easylist.txt",
            "ublock/lists/easyprivacy.txt",
            "ublock/lists/serverlist.txt"
        };
        Set<String> badfilters = new HashSet<>(512);
        List<String> rawNet = new ArrayList<>(135000);
        List<String> rawGenericCss = new ArrayList<>(25000);
        Set<String> genericCssExceptions = new HashSet<>(512);

        for (String asset : assetLists) {
            try (BufferedReader br = new BufferedReader(new InputStreamReader(
                    ctx.getAssets().open(asset), StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) {
                    line = line.trim();
                    if (line.isEmpty() || isComment(line)) continue;
                    if (line.startsWith("127.0.0.1 ") || line.startsWith("0.0.0.0 ")) {
                        String host = line.substring(line.indexOf(' ') + 1).trim();
                        int c = host.indexOf('#');
                        if (c >= 0) host = host.substring(0, c).trim();
                        if (!host.isEmpty() && !host.equals("localhost")) {
                            rawNet.add("||" + host + "^");
                        }
                        continue;
                    }
                    if (isCosmeticOrScriptletLine(line)) {
                        classifyCosmeticOrScriptlet(line, rawGenericCss, genericCssExceptions, false);
                    } else {
                        if (line.contains("badfilter")) {
                            String norm = stripBadfilterOption(line);
                            if (norm != null) { badfilters.add(norm); continue; }
                        }
                        rawNet.add(line);
                    }
                }
            } catch (Exception ignored) {}
        }

        for (String netLine : rawNet) {
            if (!badfilters.isEmpty() && badfilters.contains(netLine)) continue;
            try { parseNet(netLine); } catch (RuntimeException ignored) {}
        }

        StringBuilder cssSb = new StringBuilder(rawGenericCss.size() * 24);
        int batch = 0;
        for (String sel : rawGenericCss) {
            if (genericCssExceptions.contains(sel)) continue;
            if (batch > 0) cssSb.append(',');
            cssSb.append(sel);
            batch++;
            if (batch >= 64) {
                cssSb.append("{display:none!important}\n");
                batch = 0;
            }
        }
        if (batch > 0) cssSb.append("{display:none!important}\n");
        this.genericCssChunks = cssSb.toString();
        this.bundledLoaded = true;
    }

    synchronized String getScriptletsBundle(Context ctx) {
        if (scriptletsBundleCache != null) return scriptletsBundleCache;
        if (ctx == null) return "";
        try (BufferedReader br = new BufferedReader(new InputStreamReader(
                ctx.getAssets().open("ublock/scriptlets-bundle.js"), StandardCharsets.UTF_8))) {
            StringBuilder sb = new StringBuilder(320000);
            char[] buf = new char[8192];
            int n;
            while ((n = br.read(buf)) >= 0) sb.append(buf, 0, n);
            scriptletsBundleCache = sb.toString();
        } catch (Exception ignored) {
            scriptletsBundleCache = "";
        }
        return scriptletsBundleCache;
    }

    private void loadLines(String text) {
        if (text == null || text.isEmpty()) return;
        for (String raw : text.split("\\r?\\n")) {
            String line = raw.trim();
            if (line.isEmpty() || isComment(line) || !isAbpLine(line)) continue;
            try {
                if (!isCosmeticOrScriptletLine(line)) parseNet(line);
                else classifyCosmeticOrScriptlet(line, null, null, true);
            } catch (RuntimeException ignored) {}
        }
    }

    static boolean isComment(String s) {
        if (s.startsWith("!") || s.startsWith("[")) return true;
        return s.startsWith("#") && !s.startsWith("##") && !s.startsWith("#@#") && !s.startsWith("#?#");
    }

    static boolean isAbpLine(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return false;
        if (s.startsWith("!") || s.startsWith("[") || s.startsWith("|") || s.startsWith("@@")) return true;
        if (isCosmeticOrScriptletLine(s)) return true;
        if (s.length() > 2 && s.startsWith("/") && s.endsWith("/")) return true;
        return s.indexOf('^') >= 0 || s.indexOf('$') >= 0;
    }

    private static boolean isCosmeticOrScriptletLine(String s) {
        return s.contains("##") || s.contains("#@#") || s.contains("#?#") || s.contains("#$#") || s.contains("#%#");
    }

    private static String stripBadfilterOption(String line) {
        int d = line.lastIndexOf('$');
        if (d < 0) return null;
        String pat = line.substring(0, d);
        String[] parts = line.substring(d + 1).split(",");
        List<String> kept = new ArrayList<>();
        boolean hadBad = false;
        for (String p : parts) {
            if (p.trim().equalsIgnoreCase("badfilter")) hadBad = true;
            else if (!p.trim().isEmpty()) kept.add(p.trim());
        }
        if (!hadBad) return null;
        return kept.isEmpty() ? pat : (pat + "$" + String.join(",", kept));
    }

    EvalResult evaluate(String url, String type, String pageUrl) {
        if (url == null || url.isEmpty()) {
            return new EvalResult(false, false, false, null, null, Collections.emptyList(), 0);
        }
        int bit = typeBit(type);
        String host = hostOf(url);
        if (host == null) {
            return new EvalResult(false, false, false, null, null, Collections.emptyList(), 0);
        }
        String pageHost = hostOf(pageUrl);
        boolean third = bit != T_DOC && pageHost != null && !sameSite(host, pageHost);
        String lowerUrl = url.toLowerCase(Locale.US);

        List<Net> blockCandidates = collectCandidates(blockByHost, blockGeneric, host);
        List<Net> allowCandidates = collectCandidates(allowByHost, allowGeneric, host);

        int exFlags = 0;
        if (bit == T_DOC) {
            for (Net r : allowCandidates) {
                if (r.exceptionFlags != 0 && ruleMatches(r, url, lowerUrl, host, pageHost, bit, third)) {
                    exFlags |= r.exceptionFlags;
                }
            }
        }

        boolean blocked = false;
        boolean allowed = false;
        boolean important = false;
        String redirectToken = null;
        String redirectRuleToken = null;
        String currentUrl = url;
        List<String> cspList = null;

        for (Net r : blockCandidates) {
            if (!ruleMatches(r, currentUrl, lowerUrl, host, pageHost, bit, third)) continue;
            if (r.csp != null) {
                if (cspList == null) cspList = new ArrayList<>(2);
                cspList.add(r.csp);
                continue;
            }
            if (r.removeParam != null) {
                String next = applyRemoveParam(currentUrl, r.removeParam);
                if (next != null && !next.equals(currentUrl)) {
                    currentUrl = next;
                    lowerUrl = currentUrl.toLowerCase(Locale.US);
                }
                continue;
            }
            if (r.urlSkip != null) {
                String skipped = applyUrlSkip(currentUrl, r.urlSkip);
                if (skipped != null && !skipped.equals(currentUrl)) {
                    currentUrl = skipped;
                    lowerUrl = currentUrl.toLowerCase(Locale.US);
                }
                continue;
            }
            if (r.redirectRuleOnly) {
                if (redirectRuleToken == null) redirectRuleToken = r.redirect;
                continue;
            }
            blocked = true;
            if (r.important) important = true;
            if (r.redirect != null && redirectToken == null) redirectToken = r.redirect;
        }

        if (!important) {
            for (Net r : allowCandidates) {
                if (!ruleMatches(r, currentUrl, lowerUrl, host, pageHost, bit, third)) continue;
                if (r.csp != null && cspList != null) {
                    cspList.remove(r.csp);
                    continue;
                }
                if (r.removeParam != null || r.urlSkip != null) {
                    currentUrl = url;
                    continue;
                }
                blocked = false;
                allowed = true;
                redirectToken = null;
                redirectRuleToken = null;
                break;
            }
        }

        if (blocked && redirectToken == null && redirectRuleToken != null) {
            redirectToken = redirectRuleToken;
        }

        String modified = !currentUrl.equals(url) ? currentUrl : null;
        return new EvalResult(
            blocked,
            allowed,
            important,
            redirectToken,
            modified,
            cspList == null ? Collections.emptyList() : cspList,
            exFlags
        );
    }

    boolean shouldBlock(String url, String type, String pageUrl) {
        return evaluate(url, type, pageUrl).blocked;
    }

    WebResourceResponse redirectResponseFor(String token) {
        return redirects != null ? redirects.responseFor(token) : null;
    }

    private static List<Net> collectCandidates(Map<String, List<Net>> byHost, List<Net> generic, String host) {
        List<Net> out = new ArrayList<>(generic.size() + 32);
        out.addAll(generic);
        String cur = host;
        while (cur != null && !cur.isEmpty()) {
            List<Net> bucket = byHost.get(cur);
            if (bucket != null) out.addAll(bucket);
            int dot = cur.indexOf('.');
            cur = dot >= 0 ? cur.substring(dot + 1) : null;
        }
        return out;
    }

    private void parseNet(String line) {
        Net rule = new Net();
        if (line.startsWith("@@")) { rule.allow = true; line = line.substring(2); }
        String pattern = line, opts = null;
        if (line.startsWith("/")) {
            int close = line.lastIndexOf('/');
            if (close > 0) {
                String rest = line.substring(close + 1);
                if (rest.isEmpty()) pattern = line;
                else if (rest.startsWith("$")) { pattern = line.substring(0, close + 1); opts = rest.substring(1); }
            }
        }
        if (opts == null && !(pattern.length() > 2 && pattern.startsWith("/") && pattern.endsWith("/"))) {
            int d = line.lastIndexOf('$');
            if (d >= 0) { pattern = line.substring(0, d); opts = line.substring(d + 1); }
        }
        boolean matchCase = false;
        int types = 0, notTypes = 0;
        if (opts != null && !opts.isEmpty()) {
            for (String o : opts.split(",")) {
                o = o.trim();
                if (o.isEmpty()) continue;
                boolean neg = o.startsWith("~");
                String name = neg ? o.substring(1) : o;
                String val = null;
                int eq = name.indexOf('=');
                if (eq >= 0) { val = name.substring(eq + 1); name = name.substring(0, eq); }
                switch (name.toLowerCase(Locale.US)) {
                    case "third-party": case "3p": rule.party = neg ? 2 : 1; break;
                    case "first-party": case "1p": rule.party = neg ? 1 : 2; break;
                    case "match-case": matchCase = true; break;
                    case "important": rule.important = true; break;
                    case "domain": case "from":
                        if (val == null) return;
                        rule.domInc = new ArrayList<>();
                        rule.domExc = new ArrayList<>();
                        for (String dom : val.split("\\|")) {
                            dom = dom.trim().toLowerCase(Locale.US);
                            if (dom.isEmpty()) continue;
                            if (dom.startsWith("~")) rule.domExc.add(dom.substring(1)); else rule.domInc.add(dom);
                        }
                        break;
                    case "to":
                        if (val == null) return;
                        rule.toInc = new ArrayList<>();
                        rule.toExc = new ArrayList<>();
                        for (String dom : val.split("\\|")) {
                            dom = dom.trim().toLowerCase(Locale.US);
                            if (dom.isEmpty()) continue;
                            if (dom.startsWith("~")) rule.toExc.add(dom.substring(1)); else rule.toInc.add(dom);
                        }
                        break;
                    case "denyallow":
                        if (val == null) return;
                        rule.denyAllow = new ArrayList<>();
                        for (String dom : val.split("\\|")) {
                            dom = dom.trim().toLowerCase(Locale.US);
                            if (!dom.isEmpty()) rule.denyAllow.add(dom);
                        }
                        break;
                    case "redirect":
                        if (val == null || val.isEmpty()) return;
                        rule.redirect = val;
                        break;
                    case "redirect-rule":
                        if (val == null || val.isEmpty()) return;
                        rule.redirect = val;
                        rule.redirectRuleOnly = true;
                        break;
                    case "removeparam":
                        rule.removeParam = val == null ? "" : val;
                        break;
                    case "urlskip":
                        if (val == null || val.isEmpty()) return;
                        rule.urlSkip = val;
                        break;
                    case "csp":
                        rule.csp = val == null ? "" : val;
                        break;
                    case "generichide": case "ghide":
                        rule.exceptionFlags |= EX_GENERICHIDE;
                        types |= T_DOC;
                        break;
                    case "specifichide": case "shide":
                        rule.exceptionFlags |= EX_SPECIFICHIDE;
                        types |= T_DOC;
                        break;
                    case "elemhide": case "ehide":
                        rule.exceptionFlags |= EX_ELEMHIDE;
                        types |= T_DOC;
                        break;
                    case "popup":
                        if (neg) notTypes |= T_POPUP; else types |= T_POPUP;
                        break;
                    case "all": types |= T_EVERYTHING; break;
                    case "document": case "doc": if (neg) notTypes |= T_DOC; else types |= T_DOC; break;
                    case "subdocument": case "frame": if (neg) notTypes |= T_SUBDOC; else types |= T_SUBDOC; break;
                    case "script": if (neg) notTypes |= T_SCRIPT; else types |= T_SCRIPT; break;
                    case "image": if (neg) notTypes |= T_IMAGE; else types |= T_IMAGE; break;
                    case "stylesheet": case "css": if (neg) notTypes |= T_STYLE; else types |= T_STYLE; break;
                    case "xmlhttprequest": case "xhr": if (neg) notTypes |= T_XHR; else types |= T_XHR; break;
                    case "media": if (neg) notTypes |= T_MEDIA; else types |= T_MEDIA; break;
                    case "font": if (neg) notTypes |= T_FONT; else types |= T_FONT; break;
                    case "ping": if (neg) notTypes |= T_PING; else types |= T_PING; break;
                    case "object": if (neg) notTypes |= T_OBJECT; else types |= T_OBJECT; break;
                    case "other": if (neg) notTypes |= T_OTHER; else types |= T_OTHER; break;
                    case "badfilter": return;
                    default: return;
                }
            }
        }
        rule.mask = (types != 0 ? types : T_ALL_BUT_DOC) & ~notTypes;
        pattern = pattern.trim();
        if (pattern.isEmpty() && rule.domInc.isEmpty() && rule.toInc.isEmpty()
                && rule.removeParam == null && rule.csp == null) return;

        compilePattern(rule, pattern, matchCase);
        if (rule.re == null && !pattern.isEmpty() && rule.anchorHost == null) return;

        Map<String, List<Net>> byHost = rule.allow ? allowByHost : blockByHost;
        List<Net> generic = rule.allow ? allowGeneric : blockGeneric;
        if (rule.anchorHost != null && !rule.anchorHost.endsWith(".*")) {
            byHost.computeIfAbsent(rule.anchorHost, k -> new ArrayList<>(4)).add(rule);
        } else {
            generic.add(rule);
        }
    }

    private static void compilePattern(Net rule, String p, boolean matchCase) {
        int flags = matchCase ? 0 : Pattern.CASE_INSENSITIVE;
        if (p.isEmpty()) { rule.re = null; return; }
        try {
            if (p.length() > 2 && p.startsWith("/") && p.endsWith("/")) {
                rule.re = Pattern.compile(p.substring(1, p.length() - 1), flags);
                return;
            }
        } catch (PatternSyntaxException e) { return; }

        StringBuilder sb = new StringBuilder();
        int i = 0;
        if (p.startsWith("||")) {
            sb.append("^[a-z][a-z0-9+.\\-]*://(?:[^/?#]*\\.)?");
            i = 2;
            int j = i;
            while (j < p.length() && "^/*?|$:".indexOf(p.charAt(j)) < 0) j++;
            boolean clean = j == p.length() || p.charAt(j) != '*';
            if (clean && j > i) {
                rule.anchorHost = p.substring(i, j).toLowerCase(Locale.US);
                if (j == p.length() - 1 && p.charAt(j) == '^') {
                    rule.re = null;
                    return;
                }
            }
        } else if (p.startsWith("|")) {
            sb.append('^');
            i = 1;
        }
        int end = p.length();
        boolean endAnchor = false;
        if (end > i && p.charAt(end - 1) == '|') { endAnchor = true; end--; }

        String bestNeedle = "";
        StringBuilder curLit = new StringBuilder();
        for (int k = i; k < end; k++) {
            char c = p.charAt(k);
            if (c == '*' || c == '^') {
                if (curLit.length() > bestNeedle.length()) bestNeedle = curLit.toString();
                curLit.setLength(0);
            } else {
                curLit.append(c);
            }
        }
        if (curLit.length() > bestNeedle.length()) bestNeedle = curLit.toString();
        if (bestNeedle.length() >= 4) rule.literalNeedle = bestNeedle.toLowerCase(Locale.US);

        for (; i < end; i++) {
            char c = p.charAt(i);
            if (c == '*') sb.append(".*");
            else if (c == '^') sb.append("(?:[^a-zA-Z0-9_.%\\-]|$)");
            else if ("\\.[]{}()+-?|$".indexOf(c) >= 0) sb.append('\\').append(c);
            else sb.append(c);
        }
        if (endAnchor) sb.append('$');
        try {
            rule.re = Pattern.compile(sb.toString(), flags);
        } catch (PatternSyntaxException e) {
            rule.re = null;
        }
    }

    private boolean ruleMatches(Net r, String url, String lowerUrl, String host, String pageHost, int bit, boolean third) {
        if ((r.mask & bit) == 0) return false;
        if (r.party == 1 && !third) return false;
        if (r.party == 2 && third) return false;
        if (!r.domInc.isEmpty() || !r.domExc.isEmpty()) {
            if (pageHost == null) return false;
            if (!r.domInc.isEmpty() && !anyDomain(r.domInc, pageHost)) return false;
            if (anyDomain(r.domExc, pageHost)) return false;
        }
        if (!r.toInc.isEmpty() || !r.toExc.isEmpty()) {
            if (!r.toInc.isEmpty() && !anyDomain(r.toInc, host)) return false;
            if (anyDomain(r.toExc, host)) return false;
        }
        if (!r.denyAllow.isEmpty() && anyDomain(r.denyAllow, host)) return false;
        if (r.anchorHost != null && !matchesDomainToken(r.anchorHost, host)) return false;
        if (r.literalNeedle != null && lowerUrl.indexOf(r.literalNeedle) < 0) return false;
        if (r.re == null) return true;
        return r.re.matcher(url).find();
    }

    private static String applyRemoveParam(String url, String directive) {
        int q = url.indexOf('?');
        if (q < 0) return url;
        int hash = url.indexOf('#', q);
        String base = url.substring(0, q);
        String query = hash >= 0 ? url.substring(q + 1, hash) : url.substring(q + 1);
        String frag = hash >= 0 ? url.substring(hash) : "";
        if (query.isEmpty()) return url;
        if (directive.isEmpty()) return base + frag;

        boolean invert = directive.startsWith("~");
        String spec = invert ? directive.substring(1) : directive;
        Pattern re = null;
        if (spec.startsWith("/") && spec.lastIndexOf('/') > 0) {
            int last = spec.lastIndexOf('/');
            String flagsStr = spec.substring(last + 1);
            int flags = flagsStr.contains("i") ? Pattern.CASE_INSENSITIVE : 0;
            try { re = Pattern.compile(spec.substring(1, last), flags); } catch (Exception ignored) { return url; }
        }

        String[] pairs = query.split("&");
        List<String> kept = new ArrayList<>(pairs.length);
        for (String pair : pairs) {
            int eq = pair.indexOf('=');
            String name = eq >= 0 ? pair.substring(0, eq) : pair;
            boolean match = re != null ? re.matcher(pair).find() : name.equals(spec);
            if (invert ? match : !match) kept.add(pair);
        }
        if (kept.size() == pairs.length) return url;
        return kept.isEmpty() ? (base + frag) : (base + "?" + String.join("&", kept) + frag);
    }

    private static String applyUrlSkip(String url, String steps) {
        String cur = url;
        for (String step : steps.trim().split("\\s+")) {
            if (step.isEmpty() || step.equals("-blocked")) continue;
            if (step.startsWith("?")) {
                String val = extractQueryParam(cur, step.substring(1));
                if (val == null || val.isEmpty()) return null;
                cur = val;
            } else if (step.equals("#")) {
                int h = cur.indexOf('#');
                if (h < 0 || h + 1 >= cur.length()) return null;
                cur = cur.substring(h + 1);
            } else if (step.startsWith("/") && step.endsWith("/") && step.length() > 2) {
                try {
                    Matcher m = Pattern.compile(step.substring(1, step.length() - 1)).matcher(cur);
                    if (!m.find() || m.groupCount() < 1) return null;
                    cur = m.group(1);
                } catch (Exception e) { return null; }
            } else if (step.equals("+https")) {
                if (!cur.startsWith("http://") && !cur.startsWith("https://")) cur = "https://" + cur;
            } else if (step.equals("-base64") || step.equals("-safebase64")) {
                try {
                    String b64 = step.equals("-safebase64") ? cur.replace('-', '+').replace('_', '/') : cur;
                    cur = new String(Base64.getDecoder().decode(b64), StandardCharsets.UTF_8);
                } catch (Exception e) { return null; }
            } else if (step.equals("-uricomponent")) {
                try {
                    cur = URLDecoder.decode(cur, StandardCharsets.UTF_8.name());
                } catch (Exception e) { return null; }
            }
        }
        return (cur.startsWith("http://") || cur.startsWith("https://")) ? cur : null;
    }

    private static String extractQueryParam(String url, String target) {
        int q = url.indexOf('?');
        if (q < 0) return null;
        int h = url.indexOf('#', q);
        String query = h >= 0 ? url.substring(q + 1, h) : url.substring(q + 1);
        for (String pair : query.split("&")) {
            int eq = pair.indexOf('=');
            String k = eq >= 0 ? pair.substring(0, eq) : pair;
            if (k.equals(target)) {
                String v = eq >= 0 ? pair.substring(eq + 1) : "";
                try { return URLDecoder.decode(v, StandardCharsets.UTF_8.name()); } catch (Exception e) { return v; }
            }
        }
        return null;
    }

    static int typeBit(String type) {
        if (type == null) return T_OTHER;
        switch (type) {
            case "document": return T_DOC;
            case "sub_frame": return T_SUBDOC;
            case "script": return T_SCRIPT;
            case "image": return T_IMAGE;
            case "stylesheet": return T_STYLE;
            case "xmlhttprequest": return T_XHR;
            case "media": return T_MEDIA;
            case "font": return T_FONT;
            case "ping": return T_PING;
            case "object": return T_OBJECT;
            case "popup": return T_POPUP;
            default: return T_OTHER;
        }
    }

    // ---------------------------------------------------------------------------------------
    // Cosmetic & Scriptlet Filters
    // ---------------------------------------------------------------------------------------
    private void classifyCosmeticOrScriptlet(String line, List<String> rawGenericCss, Set<String> genericCssExceptions, boolean isCustom) {
        int idx = -1, len = 0;
        boolean exception = false;
        String[] seps = {"#@#", "#?#", "##"};
        for (String sep : seps) {
            int i = line.indexOf(sep);
            if (i >= 0 && (idx < 0 || i < idx)) { idx = i; len = sep.length(); exception = sep.equals("#@#"); }
        }
        if (idx < 0) return;
        String domains = line.substring(0, idx).trim();
        String body = line.substring(idx + len).trim();
        if (body.isEmpty() || body.startsWith("^")) return;

        if (body.startsWith("+js(") && body.endsWith(")")) {
            parseScriptlet(domains, body.substring(4, body.length() - 1), exception);
            return;
        }

        Cosm c = new Cosm();
        c.exception = exception;
        c.custom = isCustom;
        if (!domains.isEmpty()) {
            c.inc = new ArrayList<>(2);
            c.exc = new ArrayList<>(2);
            for (String d : domains.split(",")) {
                d = d.trim().toLowerCase(Locale.US);
                if (d.isEmpty()) continue;
                if (d.startsWith("~")) c.exc.add(d.substring(1)); else c.inc.add(d);
            }
        }
        if (!parseSelector(c, body)) return;

        if (c.inc.isEmpty() && c.exc.isEmpty() && c.ops == null && c.style == null && rawGenericCss != null) {
            if (c.exception) genericCssExceptions.add(c.base);
            else rawGenericCss.add(c.base);
            return;
        }

        if (c.inc.isEmpty()) {
            cosmGeneric.add(c);
        } else {
            for (String d : c.inc) {
                String key = d.endsWith(".*") ? d.substring(0, d.length() - 2) : d;
                cosmByHost.computeIfAbsent(key, k -> new ArrayList<>(4)).add(c);
            }
        }
    }

    private void parseScriptlet(String domains, String inner, boolean exception) {
        List<String> args = splitScriptletArgs(inner);
        if (args.isEmpty() || args.get(0).isEmpty()) return;
        ScriptletRule sr = new ScriptletRule();
        sr.exception = exception;
        sr.name = args.get(0);
        sr.args = args.size() > 1 ? args.subList(1, args.size()) : Collections.emptyList();
        if (!domains.isEmpty()) {
            sr.inc = new ArrayList<>(2);
            sr.exc = new ArrayList<>(2);
            for (String d : domains.split(",")) {
                d = d.trim().toLowerCase(Locale.US);
                if (d.isEmpty()) continue;
                if (d.startsWith("~")) sr.exc.add(d.substring(1)); else sr.inc.add(d);
            }
        }
        if (sr.inc.isEmpty()) {
            scriptletGeneric.add(sr);
        } else {
            for (String d : sr.inc) {
                String key = d.endsWith(".*") ? d.substring(0, d.length() - 2) : d;
                scriptletByHost.computeIfAbsent(key, k -> new ArrayList<>(4)).add(sr);
            }
        }
    }

    private static List<String> splitScriptletArgs(String s) {
        List<String> out = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        char quote = 0;
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            if (ch == '\\' && i + 1 < s.length()) {
                cur.append(s.charAt(++i));
                continue;
            }
            if (quote != 0) {
                if (ch == quote) quote = 0;
                else cur.append(ch);
            } else {
                if ((ch == '\'' || ch == '"' || ch == '`') && cur.toString().trim().isEmpty()) {
                    cur.setLength(0);
                    quote = ch;
                } else if (ch == ',') {
                    out.add(cur.toString().trim());
                    cur.setLength(0);
                } else {
                    cur.append(ch);
                }
            }
        }
        out.add(cur.toString().trim());
        return out;
    }

    private static final String[] PROC_OPS = {
        ":has-text(", ":-abp-contains(", ":contains(", ":upward(", ":remove()", ":remove-attr(",
        ":remove-class(", ":matches-css(", ":matches-css-before(", ":matches-css-after(",
        ":matches-attr(", ":matches-path(", ":xpath(", ":style("
    };

    private static boolean parseSelector(Cosm c, String sel) {
        int first = -1;
        for (String op : PROC_OPS) {
            int i = sel.indexOf(op);
            if (i >= 0 && (first < 0 || i < first)) first = i;
        }
        if (first < 0) { c.base = sel; return true; }
        String base = sel.substring(0, first).trim();
        c.base = base.isEmpty() ? "*" : base;
        String rest = sel.substring(first).trim();
        List<String[]> ops = new ArrayList<>();
        while (!rest.isEmpty()) {
            String matched = null;
            for (String op : PROC_OPS) if (rest.startsWith(op)) { matched = op; break; }
            if (matched == null) return false;
            int open = matched.length() - 1;
            int depth = 0, close = -1;
            for (int i = open; i < rest.length(); i++) {
                char ch = rest.charAt(i);
                if (ch == '\\') { i++; continue; }
                if (ch == '(') depth++;
                else if (ch == ')') { depth--; if (depth == 0) { close = i; break; } }
            }
            if (close < 0) return false;
            String arg = rest.substring(open + 1, close);
            String name = matched.substring(1, matched.length() - 1);
            if (name.equals("-abp-contains") || name.equals("contains")) name = "has-text";
            ops.add(new String[] { name, arg });
            rest = rest.substring(close + 1).trim();
        }
        if (ops.size() == 1 && ops.get(0)[0].equals("style")) { c.style = ops.get(0)[1]; return true; }
        for (String[] o : ops) if (o[0].equals("style")) return false;
        c.ops = ops;
        return true;
    }

    String cosmeticDataFor(String hostname, int pageExFlags) {
        String host = hostname == null ? "" : hostname.toLowerCase(Locale.US);
        boolean noElemHide = (pageExFlags & EX_ELEMHIDE) != 0;
        boolean noGenericHide = noElemHide || (pageExFlags & EX_GENERICHIDE) != 0;
        boolean noSpecificHide = noElemHide || (pageExFlags & EX_SPECIFICHIDE) != 0;

        StringBuilder css = new StringBuilder();
        StringBuilder proc = new StringBuilder();

        {
            List<Cosm> candidates = new ArrayList<>(cosmGeneric.size() + 32);
            if (!noGenericHide) {
                css.append(genericCssChunks);
            }
            candidates.addAll(cosmGeneric);
            if (!host.isEmpty()) {
                collectDomainCosmetics(host, candidates);
            }

            Set<String> exceptions = new HashSet<>();
            for (Cosm c : candidates) {
                if (c.exception && appliesTo(c.inc, c.exc, host)) {
                    exceptions.add(c.base + "|" + opsKey(c));
                }
            }
            Set<String> seen = new HashSet<>();
            for (Cosm c : candidates) {
                if (c.exception || !appliesTo(c.inc, c.exc, host)) continue;
                if (!c.custom) {
                    if (noElemHide) continue;
                    if (c.inc.isEmpty() && noGenericHide) continue;
                    if (!c.inc.isEmpty() && noSpecificHide) continue;
                }
                String key = c.base + "|" + opsKey(c);
                if ((!c.custom && exceptions.contains(key)) || !seen.add(key + (c.style == null ? "" : c.style))) continue;
                if (c.ops == null) {
                    css.append(c.base).append('{').append(c.style != null ? c.style : "display:none!important").append("}\n");
                } else {
                    if (proc.length() > 0) proc.append(',');
                    proc.append("{\"s\":").append(jsonString(c.base)).append(",\"o\":[");
                    for (int i = 0; i < c.ops.size(); i++) {
                        if (i > 0) proc.append(',');
                        proc.append('[').append(jsonString(c.ops.get(i)[0])).append(',').append(jsonString(c.ops.get(i)[1])).append(']');
                    }
                    proc.append("]}");
                }
            }
        }

        // Scriptlets
        StringBuilder scJson = new StringBuilder();
        if (!noElemHide && !noSpecificHide) {
            List<ScriptletRule> scCand = new ArrayList<>(scriptletGeneric.size() + 16);
            scCand.addAll(scriptletGeneric);
            if (!host.isEmpty()) collectDomainScriptlets(host, scCand);
            Set<String> scExc = new HashSet<>();
            for (ScriptletRule sr : scCand) {
                if (sr.exception && appliesTo(sr.inc, sr.exc, host)) {
                    scExc.add(sr.name + "|" + String.join("\u0001", sr.args));
                }
            }
            Set<String> scSeen = new HashSet<>();
            for (ScriptletRule sr : scCand) {
                if (sr.exception || !appliesTo(sr.inc, sr.exc, host)) continue;
                String sig = sr.name + "|" + String.join("\u0001", sr.args);
                if (scExc.contains(sig) || !scSeen.add(sig)) continue;
                if (scJson.length() > 0) scJson.append(',');
                scJson.append("{\"n\":").append(jsonString(sr.name)).append(",\"a\":[");
                for (int i = 0; i < sr.args.size(); i++) {
                    if (i > 0) scJson.append(',');
                    scJson.append(jsonString(sr.args.get(i)));
                }
                scJson.append("]}");
            }
        }

        return "{\"css\":" + jsonString(css.toString())
             + ",\"proc\":[" + proc + "]"
             + ",\"scriptlets\":[" + scJson + "]}";
    }

    private void collectDomainCosmetics(String host, List<Cosm> out) {
        String cur = host;
        while (cur != null && !cur.isEmpty()) {
            List<Cosm> b = cosmByHost.get(cur);
            if (b != null) out.addAll(b);
            int dot = cur.indexOf('.');
            cur = dot >= 0 ? cur.substring(dot + 1) : null;
        }
        String reg = psl != null ? psl.registrableDomain(host) : siteOf(host);
        int dot = reg.indexOf('.');
        if (dot > 0) {
            String entityBase = reg.substring(0, dot);
            List<Cosm> eb = cosmByHost.get(entityBase);
            if (eb != null) out.addAll(eb);
        }
    }

    private void collectDomainScriptlets(String host, List<ScriptletRule> out) {
        String cur = host;
        while (cur != null && !cur.isEmpty()) {
            List<ScriptletRule> b = scriptletByHost.get(cur);
            if (b != null) out.addAll(b);
            int dot = cur.indexOf('.');
            cur = dot >= 0 ? cur.substring(dot + 1) : null;
        }
        String reg = psl != null ? psl.registrableDomain(host) : siteOf(host);
        int dot = reg.indexOf('.');
        if (dot > 0) {
            String entityBase = reg.substring(0, dot);
            List<ScriptletRule> eb = scriptletByHost.get(entityBase);
            if (eb != null) out.addAll(eb);
        }
    }

    private static String opsKey(Cosm c) {
        if (c.ops == null) return "";
        StringBuilder sb = new StringBuilder();
        for (String[] o : c.ops) sb.append(o[0]).append('(').append(o[1]).append(')');
        return sb.toString();
    }

    private static boolean appliesTo(List<String> inc, List<String> exc, String host) {
        if (!exc.isEmpty() && anyDomain(exc, host)) return false;
        return inc.isEmpty() || anyDomain(inc, host);
    }

    private static boolean anyDomain(List<String> list, String host) {
        for (String d : list) {
            if (matchesDomainToken(d, host)) return true;
        }
        return false;
    }

    private static boolean matchesDomainToken(String token, String host) {
        if (token.endsWith(".*")) {
            String base = token.substring(0, token.length() - 2);
            return host.equals(base) || host.startsWith(base + ".") || host.contains("." + base + ".");
        }
        return host.equals(token) || host.endsWith("." + token);
    }

    static String hostOf(String url) {
        if (url == null || url.isEmpty()) return null;
        try {
            String h = new URI(url).getHost();
            if (h != null) return h.toLowerCase(Locale.US);
        } catch (Exception ignored) {}
        int s = url.indexOf("://");
        if (s < 0) return null;
        int e = url.length();
        for (int i = s + 3; i < url.length(); i++) {
            char ch = url.charAt(i);
            if (ch == '/' || ch == '?' || ch == '#') { e = i; break; }
        }
        String auth = url.substring(s + 3, e);
        int at = auth.lastIndexOf('@');
        if (at >= 0) auth = auth.substring(at + 1);
        int colon = auth.lastIndexOf(':');
        if (colon > 0 && auth.indexOf(']') < colon) auth = auth.substring(0, colon);
        return auth.isEmpty() ? null : auth.toLowerCase(Locale.US);
    }

    private static final Set<String> SECOND_LEVEL = new HashSet<>(Arrays.asList(
        "co", "com", "net", "org", "gov", "edu", "ac", "or", "go", "web", "sch", "my", "biz"));

    static String siteOf(String host) {
        String[] p = host.split("\\.");
        if (p.length <= 2) return host;
        String last = p[p.length - 1], second = p[p.length - 2];
        int keep = (last.length() == 2 && SECOND_LEVEL.contains(second)) ? 3 : 2;
        if (p.length < keep) return host;
        StringBuilder sb = new StringBuilder();
        for (int i = p.length - keep; i < p.length; i++) { if (sb.length() > 0) sb.append('.'); sb.append(p[i]); }
        return sb.toString();
    }

    boolean sameSite(String a, String b) {
        if (psl != null) return psl.sameSite(a, b);
        return siteOf(a).equals(siteOf(b));
    }

    static String jsonString(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20 || c == 0x2028 || c == 0x2029) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.append('"').toString();
    }
}
