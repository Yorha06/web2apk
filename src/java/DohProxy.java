package com.myexample.webtoapk;

import android.util.Base64;
import android.util.Log;

import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.net.UnknownHostException;
import java.io.DataInputStream;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * A small proxy that lives inside the app and listens on 127.0.0.1 only. The WebView is pointed at
 * it (ProxyController), and for every site it looks the address up over DNS-over-HTTPS (RFC 8484)
 * instead of asking the network's DNS, then connects to that address itself.
 *
 *   - HTTPS sites arrive as CONNECT host:port and are tunnelled untouched: the proxy never sees
 *     the page, only the host name it has to resolve.
 *   - Plain http:// requests are forwarded with "Connection: close", one request per connection.
 *   - If the DoH server cannot be reached, says "no such domain", or its addresses do not connect,
 *     the phone's own resolver (incl. Private DNS) is used, so a broken DoH endpoint never leaves
 *     the app with a blank screen.
 *
 * This only helps against blocking done by DNS. A network that blocks the IP address, or looks at
 * the host name inside the TLS handshake, still blocks the site.
 */
final class DohProxy {
    private static final String TAG = "WebToApk";
    private static final long MIN_TTL_MS = 30_000L;
    private static final long MAX_TTL_MS = 10 * 60_000L;

    private static final class Cached {
        final List<InetAddress> addrs;
        final long expires;
        Cached(List<InetAddress> addrs, long expires) { this.addrs = addrs; this.expires = expires; }
    }

    /** One way to ask a DNS server: DoH over HTTPS (port 443) or DoT over TLS (port 853). */
    private interface Transport {
        byte[] exchange(byte[] query) throws IOException;
        String label();
    }

    private final ExecutorService pool = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "doh-proxy");
        t.setDaemon(true);
        return t;
    });
    private final Map<String, Cached> cache = new ConcurrentHashMap<>();
    private final List<Transport> transports = new ArrayList<>();
    private volatile int preferred = 0;
    private volatile ServerSocket server;
    // When every DNS server fails (blocked, slow, down) they are skipped for a while, so every site does
    // not wait out the timeouts again: the phone's own DNS (incl. its Private DNS) is used straight away.
    private volatile long dohDownUntil = 0L;
    private static final long DOH_COOLDOWN_MS = 60_000L;

    /** setting: "cloudflare", "google", "quad9", "adguard", a bare host such as dns.google, an https://
        DoH endpoint, or tls://host[:port] for DNS-over-TLS (what Android's Private DNS uses). The named
        presets are tried over DoH on several IP addresses and then over DoT, so one blocked port or
        address does not take custom DNS down. */
    DohProxy(String setting) {
        String s = setting == null ? "" : setting.trim();
        String k = s.toLowerCase(Locale.US);
        switch (k) {
            case "google": case "dns.google": case "dns.google.com":
                preset("8.8.8.8", "8.8.4.4", "dns.google"); break;
            case "quad9": case "dns.quad9.net":
                preset("9.9.9.9", "149.112.112.112", "dns.quad9.net"); break;
            case "adguard": case "dns.adguard-dns.com":
                preset("94.140.14.14", "94.140.15.15", "dns.adguard-dns.com"); break;
            case "cloudflare": case "": case "cloudflare-dns.com": case "one.one.one.one":
                preset("1.1.1.1", "1.0.0.1", "cloudflare-dns.com"); break;
            default:
                if (k.startsWith("tls://")) {
                    String hp = s.substring(6);
                    int port = 853;
                    int c = hp.lastIndexOf(':');
                    if (c > 0 && hp.indexOf(':') == c) {
                        try { port = Integer.parseInt(hp.substring(c + 1)); } catch (NumberFormatException ignored) { }
                        hp = hp.substring(0, c);
                    }
                    transports.add(new DotTransport(hp, hp, port));
                } else if (k.startsWith("https://")) {
                    transports.add(new DohTransport(s));
                } else if (s.matches("[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")) {
                    transports.add(new DohTransport("https://" + s + "/dns-query"));
                } else {
                    preset("1.1.1.1", "1.0.0.1", "cloudflare-dns.com");
                }
        }
    }

    private void preset(String ip1, String ip2, String name) {
        transports.add(new DohTransport("https://" + ip1 + "/dns-query"));
        transports.add(new DohTransport("https://" + ip2 + "/dns-query"));
        transports.add(new DotTransport(ip1, name, 853));
        transports.add(new DotTransport(ip2, name, 853));
    }

    static boolean isSystem(String setting) {
        String s = setting == null ? "" : setting.trim().toLowerCase(Locale.US);
        return s.equals("system") || s.equals("sistem") || s.equals("default") || s.equals("hp") || s.equals("phone");
    }

    private static final class DohTransport implements Transport {
        private final String url;
        DohTransport(String url) { this.url = url; }
        public String label() { return "DoH " + url.replaceFirst("^https://", "").replaceFirst("/dns-query$", ""); }
        public byte[] exchange(byte[] q) throws IOException {
            String b64 = Base64.encodeToString(q, Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP);
            URL u = new URL(url + (url.indexOf('?') >= 0 ? "&" : "?") + "dns=" + b64);
            HttpURLConnection c = (HttpURLConnection) u.openConnection();
            try {
                c.setConnectTimeout(3_000);
                c.setReadTimeout(4_000);
                c.setUseCaches(false);
                c.setRequestProperty("Accept", "application/dns-message");
                int code = c.getResponseCode();
                if (code != 200) throw new IOException("HTTP " + code);
                ByteArrayOutputStream bo = new ByteArrayOutputStream();
                try (InputStream in = c.getInputStream()) {
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = in.read(buf)) >= 0) {
                        bo.write(buf, 0, n);
                        if (bo.size() > 65535) throw new IOException("answer too large");
                    }
                }
                return bo.toByteArray();
            } finally {
                c.disconnect();
            }
        }
    }

    /** DNS-over-TLS (RFC 7858): the same transport Android's "Private DNS" uses, on port 853. */
    private static final class DotTransport implements Transport {
        private final String address, serverName;
        private final int port;
        DotTransport(String address, String serverName, int port) {
            this.address = address; this.serverName = serverName; this.port = port;
        }
        public String label() { return "DoT " + address + ":" + port; }
        public byte[] exchange(byte[] q) throws IOException {
            Socket raw = new Socket();
            SSLSocket ssl = null;
            try {
                raw.connect(new InetSocketAddress(InetAddress.getByName(address), port), 3_000);
                raw.setSoTimeout(4_000);
                ssl = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault())
                        .createSocket(raw, serverName, port, true);
                ssl.startHandshake();
                if (!HttpsURLConnection.getDefaultHostnameVerifier().verify(serverName, ssl.getSession())) {
                    throw new IOException("certificate does not match " + serverName);
                }
                OutputStream o = ssl.getOutputStream();
                byte[] msg = new byte[q.length + 2];
                msg[0] = (byte) (q.length >> 8);
                msg[1] = (byte) q.length;
                System.arraycopy(q, 0, msg, 2, q.length);
                o.write(msg);
                o.flush();
                DataInputStream in = new DataInputStream(ssl.getInputStream());
                int len = in.readUnsignedShort();
                byte[] r = new byte[len];
                in.readFully(r);
                return r;
            } finally {
                closeQuiet(ssl);
                closeQuiet(raw);
            }
        }
    }

    /** Asks every DNS server once and reports what happened; used for the message shown at start-up. */
    String selfTest() {
        StringBuilder sb = new StringBuilder();
        boolean any = false;
        for (Transport t : transports) {
            try {
                Cached r = parse(t.exchange(buildQuery("example.com", 1)), 1);
                if (r.addrs.isEmpty()) throw new IOException("empty answer");
                if (!any) { preferred = transports.indexOf(t); any = true; sb.append("OK via ").append(t.label()); }
            } catch (Exception e) {
                if (!any) sb.append(t.label()).append(" failed (").append(e.getMessage()).append("); ");
            }
            if (any) break;
        }
        if (!any) sb.insert(0, "FAILED: ");
        return sb.toString();
    }

    /** Starts listening; returns the local port, or -1 when the socket could not be opened. */
    int start() {
        try {
            ServerSocket ss = new ServerSocket(0, 64, InetAddress.getByAddress(new byte[]{127, 0, 0, 1}));
            server = ss;
            Thread t = new Thread(() -> acceptLoop(ss), "doh-proxy-accept");
            t.setDaemon(true);
            t.start();
            return ss.getLocalPort();
        } catch (IOException e) {
            Log.e(TAG, "DNS proxy could not start", e);
            return -1;
        }
    }

    void stop() {
        closeQuiet(server);
        pool.shutdownNow();
    }

    private void acceptLoop(ServerSocket ss) {
        while (!ss.isClosed()) {
            try {
                final Socket c = ss.accept();
                pool.execute(() -> handle(c));
            } catch (IOException e) {
                break;
            } catch (RuntimeException e) {   // pool shut down
                break;
            }
        }
    }

    // ---- one client connection -------------------------------------------------------------

    private void handle(Socket client) {
        Socket upstream = null;
        try {
            client.setSoTimeout(15_000);          // only while the request head arrives
            client.setKeepAlive(true);
            InputStream in = client.getInputStream();
            OutputStream out = client.getOutputStream();
            String head = readHead(in);
            if (head == null) { closeQuiet(client); return; }
            int eol = head.indexOf("\r\n");
            String[] parts = head.substring(0, eol < 0 ? head.length() : eol).split(" ");
            if (parts.length < 3) { reply(out, "400 Bad Request"); closeQuiet(client); return; }
            String method = parts[0], target = parts[1], version = parts[2];

            if ("CONNECT".equalsIgnoreCase(method)) {
                String[] hp = hostPort(target, 443);
                upstream = open(hp[0], Integer.parseInt(hp[1]));
                out.write("HTTP/1.1 200 Connection Established\r\n\r\n".getBytes(StandardCharsets.ISO_8859_1));
                out.flush();
            } else if (target.regionMatches(true, 0, "http://", 0, 7)) {
                String rest = target.substring(7);
                int cut = rest.length();
                for (int i = 0; i < rest.length(); i++) {
                    char ch = rest.charAt(i);
                    if (ch == '/' || ch == '?') { cut = i; break; }
                }
                String authority = rest.substring(0, cut);
                int at = authority.lastIndexOf('@');
                if (at >= 0) authority = authority.substring(at + 1);
                String path = rest.substring(cut);
                if (path.isEmpty()) path = "/";
                else if (path.charAt(0) == '?') path = "/" + path;
                String[] hp = hostPort(authority, 80);
                upstream = open(hp[0], Integer.parseInt(hp[1]));

                StringBuilder sb = new StringBuilder();
                sb.append(method).append(' ').append(path).append(' ').append(version).append("\r\n");
                String[] lines = head.split("\r\n");
                for (int i = 1; i < lines.length; i++) {
                    String l = lines[i];
                    if (l.isEmpty()) continue;
                    String low = l.toLowerCase(Locale.US);
                    if (low.startsWith("proxy-connection:") || low.startsWith("connection:")
                            || low.startsWith("proxy-authorization:") || low.startsWith("keep-alive:")) continue;
                    sb.append(l).append("\r\n");
                }
                sb.append("Connection: close\r\n\r\n");
                OutputStream uo = upstream.getOutputStream();
                uo.write(sb.toString().getBytes(StandardCharsets.ISO_8859_1));
                uo.flush();
            } else {
                reply(out, "400 Bad Request");
                closeQuiet(client);
                return;
            }

            client.setSoTimeout(0);               // tunnels may idle for a long time
            final Socket a = client, b = upstream;
            pool.execute(() -> pipe(a, b));
            pipe(b, a);
        } catch (Exception e) {
            Log.w(TAG, "DNS proxy: " + e);
            try { reply(client.getOutputStream(), "502 Bad Gateway"); } catch (Exception ignored) {}
            closeQuiet(upstream);
            closeQuiet(client);
        }
    }

    private static void reply(OutputStream out, String status) throws IOException {
        out.write(("HTTP/1.1 " + status + "\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                .getBytes(StandardCharsets.ISO_8859_1));
        out.flush();
    }

    /** Copies bytes until either side ends, then closes both. */
    private static void pipe(Socket from, Socket to) {
        byte[] buf = new byte[16384];
        try {
            InputStream i = from.getInputStream();
            OutputStream o = to.getOutputStream();
            int n;
            while ((n = i.read(buf)) >= 0) {
                o.write(buf, 0, n);
                o.flush();
            }
        } catch (IOException ignored) {
        } finally {
            closeQuiet(from);
            closeQuiet(to);
        }
    }

    /** Reads up to and including the blank line that ends an HTTP request head; null on EOF. */
    private static String readHead(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream(512);
        int state = 0, c;
        while ((c = in.read()) >= 0) {
            b.write(c);
            if (c == '\r' && (state == 0 || state == 2)) state++;
            else if (c == '\n' && (state == 1 || state == 3)) state++;
            else state = (c == '\r') ? 1 : 0;
            if (state == 4) return b.toString("ISO-8859-1");
            if (b.size() > 32768) throw new IOException("request head too large");
        }
        return null;
    }

    /** "host", "host:port" or "[v6]:port" -> {host, port}. */
    private static String[] hostPort(String hp, int defPort) throws IOException {
        String host = hp;
        int port = defPort;
        try {
            if (hp.startsWith("[")) {
                int e = hp.indexOf(']');
                if (e < 0) throw new IOException("bad host");
                host = hp.substring(1, e);
                if (e + 1 < hp.length() && hp.charAt(e + 1) == ':') port = Integer.parseInt(hp.substring(e + 2));
            } else {
                int c = hp.lastIndexOf(':');
                if (c > 0 && hp.indexOf(':') == c) {
                    host = hp.substring(0, c);
                    port = Integer.parseInt(hp.substring(c + 1));
                }
            }
        } catch (NumberFormatException e) {
            throw new IOException("bad port");
        }
        if (host.isEmpty() || port < 1 || port > 65535) throw new IOException("bad host or port");
        return new String[]{host, Integer.toString(port)};
    }

    // ---- name resolution -------------------------------------------------------------------

    private Socket open(String host, int port) throws IOException {
        IOException last = null;
        List<InetAddress> tried = new ArrayList<>();
        for (InetAddress a : resolve(host)) {
            tried.add(a);
            Socket s = connectTo(a, port);
            if (s != null) return s;
        }
        // The DoH answer did not lead anywhere (wrong or blocked address): ask the phone's own DNS,
        // which honours Private DNS / custom DNS set on the phone, and try those addresses too.
        try {
            for (InetAddress a : InetAddress.getAllByName(host)) {
                if (tried.contains(a)) continue;
                Socket s = connectTo(a, port);
                if (s != null) return s;
            }
        } catch (IOException e) {
            last = e;
        }
        throw last != null ? last : new UnknownHostException(host);
    }

    private static Socket connectTo(InetAddress a, int port) {
        Socket s = new Socket();
        try {
            s.connect(new InetSocketAddress(a, port), 8_000);
            s.setTcpNoDelay(true);
            s.setKeepAlive(true);
            return s;
        } catch (IOException e) {
            closeQuiet(s);
            return null;
        }
    }

    List<InetAddress> resolve(String host) throws IOException {
        if (host.indexOf(':') >= 0 || host.matches("\\d{1,3}(\\.\\d{1,3}){3}")) {
            return Collections.singletonList(InetAddress.getByName(host));   // a literal: no lookup
        }
        String name = host.toLowerCase(Locale.US);
        if (name.equals("localhost") || name.endsWith(".localhost")) {
            return Arrays.asList(InetAddress.getAllByName(host));
        }
        long now = System.currentTimeMillis();
        Cached hit = cache.get(name);
        if (hit != null && hit.expires > now) return hit.addrs;
        if (now >= dohDownUntil) {
            try {
                Cached r = query(name, 1);                     // A
                if (r.addrs.isEmpty()) r = query(name, 28);    // AAAA
                if (!r.addrs.isEmpty()) {
                    cache.put(name, r);
                    return r.addrs;
                }
            } catch (UnknownHostException e) {
                // "no such domain" from the DoH server: the phone's own DNS may still know it
                // (Private DNS, custom rewrites), so fall through to the system resolver.
                Log.w(TAG, "DoH says no such domain for " + name + ", trying system DNS");
            } catch (Exception e) {
                dohDownUntil = System.currentTimeMillis() + DOH_COOLDOWN_MS;
                Log.w(TAG, "DoH lookup failed for " + name + ", using system DNS for a while: " + e);
            }
        }
        return Arrays.asList(InetAddress.getAllByName(host));
    }

    private Cached query(String name, int type) throws IOException {
        byte[] q = buildQuery(name, type);
        IOException last = null;
        int n = transports.size();
        for (int i = 0; i < n; i++) {
            Transport t = transports.get((preferred + i) % n);
            byte[] raw;
            try {
                raw = t.exchange(q);
            } catch (IOException e) {
                last = new IOException(t.label() + ": " + e);
                continue;
            }
            preferred = (preferred + i) % n;
            return parse(raw, type);          // "no such domain" is an answer: not retried elsewhere
        }
        throw last != null ? last : new IOException("no DNS server configured");
    }

    static byte[] buildQuery(String name, int type) throws IOException {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        o.write(0); o.write(0);              // id 0: lets HTTP caches share the answer (RFC 8484)
        o.write(0x01); o.write(0x00);        // recursion desired
        o.write(0); o.write(1);              // one question
        for (int i = 0; i < 6; i++) o.write(0);   // no answer/authority/additional records
        for (String label : name.split("\\.")) {
            byte[] b = label.getBytes(StandardCharsets.US_ASCII);
            if (b.length == 0 || b.length > 63) throw new IOException("bad host name: " + name);
            o.write(b.length);
            o.write(b, 0, b.length);
        }
        o.write(0);
        o.write(0); o.write(type);           // QTYPE
        o.write(0); o.write(1);              // QCLASS IN
        return o.toByteArray();
    }

    static Cached parse(byte[] r, int wantType) throws IOException {
        if (r.length < 12) throw new IOException("short DNS answer");
        int rcode = u16(r, 2) & 0xF;
        int qd = u16(r, 4), an = u16(r, 6);
        if (rcode == 3) throw new UnknownHostException("no such domain");
        if (rcode != 0) throw new IOException("DNS error " + rcode);
        int p = 12;
        for (int i = 0; i < qd; i++) p = skipName(r, p) + 4;
        List<InetAddress> addrs = new ArrayList<>();
        long ttl = Long.MAX_VALUE;
        for (int i = 0; i < an; i++) {
            p = skipName(r, p);
            if (p + 10 > r.length) break;
            int type = u16(r, p);
            long t = ((long) u16(r, p + 4) << 16) | u16(r, p + 6);
            int len = u16(r, p + 8);
            p += 10;
            if (p + len > r.length) break;
            if (type == wantType && (len == 4 || len == 16)) {
                addrs.add(InetAddress.getByAddress(Arrays.copyOfRange(r, p, p + len)));
                ttl = Math.min(ttl, t);
            }
            p += len;                         // CNAME and other records are skipped
        }
        long ms = addrs.isEmpty() ? 0 : Math.max(MIN_TTL_MS, Math.min(MAX_TTL_MS, ttl * 1000L));
        return new Cached(addrs, System.currentTimeMillis() + ms);
    }

    private static int u16(byte[] b, int p) {
        if (p + 2 > b.length) throw new IllegalArgumentException("truncated DNS answer");
        return ((b[p] & 0xFF) << 8) | (b[p + 1] & 0xFF);
    }

    private static int skipName(byte[] r, int p) throws IOException {
        while (true) {
            if (p >= r.length) throw new IOException("bad DNS name");
            int l = r[p] & 0xFF;
            if (l == 0) return p + 1;
            if ((l & 0xC0) == 0xC0) return p + 2;   // compression pointer ends the name
            p += l + 1;
        }
    }

    private static void closeQuiet(Closeable c) {
        if (c == null) return;
        try { c.close(); } catch (IOException ignored) {}
    }
}
