package app.soundripple;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.function.Predicate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import javax.net.SocketFactory;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * Finding the relay over a VPN or at home, and reading a setup link. Plain Java, no Android
 * classes, so it can be tested without a device. It mirrors windows/discover.py; the design is
 * in relay/DISCOVERY.md.
 *
 * Discovery finds an address, never the token. Every probe is GET /hello?nonce=..., which
 * needs no token. A host that was only found, never told to us, gets the token only after its
 * answer carries the right proof: the HMAC-SHA256, keyed with the token we already hold, of
 * the nonce, "|" and the host:port we dialed (sent as the Host header). A host that gives no
 * proof, or a wrong one, is never sent the token, however it was found. Only private and
 * VPN (100.64.0.0/10) addresses are asked at all.
 */
final class RelayDiscovery {
    static final int RELAY_PORT = 8765;
    static final String WELL_KNOWN_NAME = "soundripple";
    static final int PROBE_TIMEOUT_MS = 1000;
    static final int NAME_LENGTH = 40;
    static final String LINK_PREFIX = "soundripple://";
    private static final int MAX_BODY = 2048;
    private static final int PROBE_THREADS = 16;
    /** A key the relay made for one device when it joined: its public id, a dot, the secret. */
    private static final Pattern DEVICE_KEY = Pattern.compile("(d-[0-9a-f]{12})\\.[A-Za-z0-9_-]{32,64}");

    private RelayDiscovery() {
    }

    /** What a relay said to /hello. verified: it proved it knows our token. */
    static final class Answer {
        final String name;
        final boolean verified;
        /** The relay would give this phone a key if asked. */
        final boolean join;

        Answer(String name, boolean verified) {
            this(name, verified, false);
        }

        Answer(String name, boolean verified, boolean join) {
            this.name = name;
            this.verified = verified;
            this.join = join;
        }
    }

    static final class Joined {
        final String host;
        final String name;
        final String line;

        Joined(String host, String name, String line) {
            this.host = host;
            this.name = name;
            this.line = line;
        }
    }

    interface Asker {
        /** The key the relay at this address gave, or null. */
        String ask(String host, int port, String name);
    }

    static final class Target {
        final String host;
        final int port;

        Target(String host, int port) {
            this.host = host;
            this.port = port;
        }

        @Override
        public boolean equals(Object other) {
            return other instanceof Target && ((Target) other).host.equals(host) && ((Target) other).port == port;
        }

        @Override
        public int hashCode() {
            return host.hashCode() * 31 + port;
        }
    }

    /** A relay that answered. */
    static final class Found {
        final String host;
        final int port;
        final boolean secure;
        final String name;
        final boolean verified;
        /** It would give this phone a key if asked. */
        boolean join;

        Found(String host, int port, boolean secure, String name, boolean verified) {
            this.host = host;
            this.port = port;
            this.secure = secure;
            this.name = name;
            this.verified = verified;
        }
    }

    /** What the saved addresses say: the token, and the port and scheme of the first one that has it. */
    static final class Login {
        final String token;
        final int port;
        final boolean secure;

        Login(String token, int port, boolean secure) {
            this.token = token;
            this.port = port;
            this.secure = secure;
        }
    }

    /** One way of naming addresses to try. A failure gives an empty list. */
    interface Source {
        List<Target> targets(int port);
    }

    interface Probe {
        Answer ask(String host, int port, boolean secure, String token);
    }

    // Which addresses may be asked

    /** A private or VPN IPv4 address in dotted form. Never a name, a public, loopback or link-local address. */
    static boolean acceptable(String host) {
        int[] p = ipv4(host);
        if (p == null) {
            return false;
        }
        return p[0] == 10
                || (p[0] == 172 && p[1] >= 16 && p[1] <= 31)
                || (p[0] == 192 && p[1] == 168)
                || (p[0] == 100 && p[1] >= 64 && p[1] <= 127);
    }

    private static int[] ipv4(String text) {
        if (text == null) {
            return null;
        }
        String[] parts = text.split("\\.", -1);
        if (parts.length != 4) {
            return null;
        }
        int[] out = new int[4];
        for (int i = 0; i < 4; i++) {
            if (!parts[i].matches("[0-9]{1,3}")) {
                return null;
            }
            out[i] = Integer.parseInt(parts[i]);
            if (out[i] > 255) {
                return null;
            }
        }
        return out;
    }

    /** A relay's display name: printable, one space between words, short. */
    static String cleanName(String text) {
        if (text == null) {
            return "";
        }
        StringBuilder out = new StringBuilder();
        for (String word : text.trim().split("\\s+")) {
            StringBuilder kept = new StringBuilder();
            word.codePoints().filter(c -> !Character.isISOControl(c) && Character.isDefined(c)
                    && Character.getType(c) != Character.FORMAT && Character.getType(c) != Character.SURROGATE
                    && Character.getType(c) != Character.PRIVATE_USE && Character.getType(c) != Character.UNASSIGNED
                    && Character.getType(c) != Character.LINE_SEPARATOR
                    && Character.getType(c) != Character.PARAGRAPH_SEPARATOR)
                    .forEach(kept::appendCodePoint);
            if (kept.length() > 0) {
                out.append(out.length() > 0 ? " " : "").append(kept);
            }
        }
        String name = out.toString();
        if (name.codePointCount(0, name.length()) > NAME_LENGTH) {
            name = name.substring(0, name.offsetByCodePoints(0, NAME_LENGTH));
        }
        return name.trim();
    }

    // Setup links

    /**
     * The relay address lines a soundripple://setup link stands for, or null when it is not a
     * usable link. The lines hold the token, so they go to the settings and nowhere else.
     */
    static List<String> parseSetupLink(String text) {
        if (text == null) {
            return null;
        }
        String link = text.trim();
        String prefix = LINK_PREFIX + "setup?";
        if (!link.startsWith(prefix)) {
            return null;
        }
        Map<String, List<String>> query = new HashMap<>();
        for (String pair : link.substring(prefix.length()).split("&")) {
            int eq = pair.indexOf('=');
            if (eq < 0) {
                continue;
            }
            try {
                String key = URLDecoder.decode(pair.substring(0, eq), "UTF-8");
                query.computeIfAbsent(key, k -> new ArrayList<>())
                        .add(URLDecoder.decode(pair.substring(eq + 1), "UTF-8"));
            } catch (Exception bad) {
                return null;
            }
        }
        if (!List.of("1").equals(query.get("v"))) {
            return null;
        }
        List<String> tokens = query.get("token");
        String token = tokens == null ? "" : tokens.get(0);
        String scheme = List.of("1").equals(query.get("tls")) ? "wss" : "ws";
        List<String> lines = new ArrayList<>();
        List<String> hosts = query.get("host");
        if (hosts == null || token.isEmpty()) {
            return null;
        }
        for (String host : hosts) {
            int colon = host.lastIndexOf(':');
            if (colon <= 0) {
                continue;
            }
            String address = host.substring(0, colon);
            if (!host.substring(colon + 1).matches("[0-9]{1,5}")) {
                continue;
            }
            int port = Integer.parseInt(host.substring(colon + 1));
            if (port < 1 || port > 65535 || !address.matches("[A-Za-z0-9._:\\[\\]-]+")) {
                continue;
            }
            lines.add(scheme + "://" + address + ":" + port + "/?token=" + quote(token));
        }
        return lines.isEmpty() ? null : lines;
    }

    /** The text with every line that is a setup link replaced by its address lines. Anything else stays. */
    static String expandSetupLinks(String text) {
        List<String> out = new ArrayList<>();
        for (String line : text.split("\r?\n", -1)) {
            List<String> lines = line.trim().startsWith(LINK_PREFIX) ? parseSetupLink(line) : null;
            out.addAll(lines == null ? List.of(line) : lines);
        }
        return String.join("\n", out);
    }

    /**
     * Existing address text with lines added in front. A saved line for a host and port that the
     * new lines name is dropped, so an old token does not stay behind.
     */
    static String mergeLines(List<String> added, String existing) {
        LinkedHashSet<String> out = new LinkedHashSet<>(added);
        List<String> named = new ArrayList<>();
        for (String line : added) {
            named.add(hostPort(line));
        }
        for (String line : existing.trim().split("\\s+")) {
            if (!line.isEmpty() && !named.contains(hostPort(line))) {
                out.add(line);
            }
        }
        return String.join("\n", out);
    }

    /** The authority (host and port, lower case) of an address line, without the token. */
    static String hostPort(String line) {
        int scheme = line.indexOf("://");
        String rest = scheme < 0 ? line : line.substring(scheme + 3);
        int end = 0;
        while (end < rest.length() && "/?#".indexOf(rest.charAt(end)) < 0) {
            end++;
        }
        return rest.substring(0, end).toLowerCase(java.util.Locale.ROOT);
    }

    /** The host of an address line, without port, or "". */
    static String hostOf(String line) {
        String hp = hostPort(line);
        int colon = hp.lastIndexOf(':');
        return colon > 0 && !hp.endsWith("]") ? hp.substring(0, colon) : hp;
    }

    /** Percent-encodes everything but letters, digits and the characters _ . - ~ . */
    static String quote(String text) {
        StringBuilder out = new StringBuilder();
        for (byte b : text.getBytes(StandardCharsets.UTF_8)) {
            int c = b & 0xff;
            if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')
                    || c == '_' || c == '.' || c == '-' || c == '~') {
                out.append((char) c);
            } else {
                out.append('%').append(String.format("%02X", c));
            }
        }
        return out.toString();
    }

    /** The token, port and scheme of the first saved address that carries a token, or null. */
    static Login savedLogin(List<String> addresses) {
        for (String line : addresses) {
            if (!line.startsWith("ws://") && !line.startsWith("wss://")) {
                continue;
            }
            int q = line.indexOf('?');
            if (q < 0) {
                continue;
            }
            String token = null;
            for (String pair : line.substring(q + 1).split("&")) {
                if (pair.startsWith("token=")) {
                    try {
                        token = URLDecoder.decode(pair.substring(6), "UTF-8");
                    } catch (Exception bad) {
                        token = null;
                    }
                    break;
                }
            }
            if (token == null || token.isEmpty() || hostOf(line).isEmpty()) {
                continue;
            }
            String hp = hostPort(line);
            String tail = hp.substring(hp.lastIndexOf(':') + 1);
            int port = hp.contains(":") && tail.matches("[0-9]{1,5}") ? Integer.parseInt(tail) : RELAY_PORT;
            return new Login(token, port, line.startsWith("wss://"));
        }
        return null;
    }

    /** The ws:// line, token included, for a relay returned by find. */
    static String addressLine(Found relay, String token) {
        return (relay.secure ? "wss" : "ws") + "://" + relay.host + ":" + relay.port + "/?token=" + quote(token);
    }

    // Probing

    /**
     * GET /hello?nonce=... at host:port. Null unless it answers as a SoundRipple relay. With a
     * token, the answer must carry the proof for the host:port dialed, and a missing or wrong
     * proof gives null. Without one nothing can be checked and verified is false. The token
     * itself is never sent.
     */
    static Answer probeHello(String host, int port, boolean secure, String token, int timeoutMs) {
        return probeHello(host, port, secure, token, timeoutMs, SocketFactory.getDefault());
    }

    static Answer probeHello(String host, int port, boolean secure, String token, int timeoutMs,
                             SocketFactory sockets) {
        String dialed = host + ":" + port;
        String nonce = nonce();
        // A key this phone got by joining names itself, so the relay proves with that key.
        Matcher mine = DEVICE_KEY.matcher(token == null ? "" : token);
        String path = "/hello?nonce=" + nonce + (mine.matches() ? "&id=" + mine.group(1) : "");
        try {
            Map<String, Object> data = get(sockets, host, port, secure, timeoutMs, path, "");
            if (data == null || !"soundripple".equals(data.get("app")) || !"relay".equals(data.get("kind"))) {
                return null;
            }
            String name = data.get("name") instanceof String ? cleanName((String) data.get("name")) : "";
            if (token == null) {
                return new Answer(name, false, Boolean.TRUE.equals(data.get("join")));
            }
            Object proof = data.get("proof");
            if (proof instanceof String && MessageDigest.isEqual(
                    ((String) proof).getBytes(StandardCharsets.UTF_8),
                    proofFor(token, nonce, dialed).getBytes(StandardCharsets.UTF_8))) {
                return new Answer(name, true);
            }
        } catch (IOException | RuntimeException bad) {
            // no answer, or not an answer worth anything
        }
        return null;
    }

    /** The hex HMAC-SHA256, keyed with the token, of nonce, "|" and host:port. */
    /** The JSON object a GET answers with, or null when the answer is not a 200. */
    private static Map<String, Object> get(SocketFactory sockets, String host, int port, boolean secure,
                                           int timeoutMs, String path, String headers) throws IOException {
        try (Socket socket = open(sockets, host, port, secure, timeoutMs)) {
            OutputStream out = socket.getOutputStream();
            out.write(("GET " + path + " HTTP/1.1\r\nHost: " + host + ":" + port + "\r\n" + headers
                    + "Accept: application/json\r\nConnection: close\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            out.flush();
            String raw = new String(readAtMost(socket.getInputStream(), MAX_BODY * 2), StandardCharsets.UTF_8);
            int split = raw.indexOf("\r\n\r\n");
            if (split < 0 || !raw.startsWith("HTTP/1.") || raw.length() < 12 || !raw.startsWith("200", 9)) {
                return null;  // a relay from before /hello answers 426, gets no proof, so no token
            }
            return parseFlatJson(raw.substring(split + 4));
        }
    }

    /** GET /join: a new key for this phone, or null. The relay decides whether to give one. */
    static String askToJoin(String host, int port, String name, int timeoutMs, SocketFactory sockets) {
        try {
            Map<String, Object> data = get(sockets, host, port, false, timeoutMs,
                    "/join?name=" + quote(cleanName(name)), "X-SoundRipple-Join: 1\r\n");
            Object key = data == null ? null : data.get("key");
            return key instanceof String && DEVICE_KEY.matcher((String) key).matches() ? (String) key : null;
        } catch (IOException | RuntimeException bad) {
            return null;
        }
    }

    /**
     * Joins the relay on the network the phone is on, with no token to type. Only addresses
     * `near` accepts count, and with offers from two addresses nothing is joined (a copied name
     * proves nothing), so a person chooses.
     */
    static Joined joinHome(Source source, Probe probe, Asker asker, Predicate<String> near, String name) {
        List<Target> targets = new ArrayList<>();
        for (Target t : new LinkedHashSet<>(source.targets(RELAY_PORT))) {
            if (near.test(t.host)) {
                targets.add(t);
            }
        }
        Set<Target> offering = new HashSet<>();
        Found relay = null;
        for (Target t : targets) {
            Answer a = probe.ask(t.host, t.port, false, null);
            if (a != null && a.join) {
                offering.add(t);
                relay = new Found(t.host, t.port, false, a.name, false);
            }
        }
        if (offering.size() != 1) {
            return null;
        }
        String key = asker.ask(relay.host, relay.port, name);
        return key == null ? null : new Joined(relay.host, relay.name, addressLine(relay, key));
    }

    static String proofFor(String token, String nonce, String dialed) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(token.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            StringBuilder hex = new StringBuilder();
            for (byte b : mac.doFinal((nonce + "|" + dialed).getBytes(StandardCharsets.UTF_8))) {
                hex.append(String.format("%02x", b & 0xff));
            }
            return hex.toString();
        } catch (java.security.GeneralSecurityException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static String nonce() {
        byte[] bytes = new byte[16];
        new SecureRandom().nextBytes(bytes);
        StringBuilder hex = new StringBuilder();
        for (byte b : bytes) {
            hex.append(String.format("%02x", b & 0xff));
        }
        return hex.toString();
    }

    private static Socket open(SocketFactory sockets, String host, int port, boolean secure, int timeoutMs)
            throws IOException {
        Socket plain = sockets.createSocket();
        try {
            plain.connect(new InetSocketAddress(host, port), timeoutMs);
            plain.setSoTimeout(timeoutMs);
            if (!secure) {
                return plain;
            }
            SSLSocket tls = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault())
                    .createSocket(plain, host, port, true);
            SSLParameters params = tls.getSSLParameters();
            params.setEndpointIdentificationAlgorithm("HTTPS");
            tls.setSSLParameters(params);
            tls.startHandshake();
            return tls;
        } catch (IOException | RuntimeException bad) {
            plain.close();
            throw bad;
        }
    }

    private static byte[] readAtMost(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[1024];
        try {
            int n;
            while (out.size() < limit && (n = in.read(buffer)) > 0) {
                out.write(buffer, 0, n);
            }
        } catch (java.net.SocketTimeoutException slow) {
            // what arrived is what there is
        }
        return out.toByteArray();
    }

    /** A flat JSON object of strings, numbers, booleans and nulls, or null for anything else. */
    static Map<String, Object> parseFlatJson(String text) {
        try {
            return new FlatJson(text.trim()).object();
        } catch (RuntimeException bad) {
            return null;
        }
    }

    private static final class FlatJson {
        private final String s;
        private int i;

        FlatJson(String s) {
            this.s = s;
        }

        Map<String, Object> object() {
            Map<String, Object> out = new HashMap<>();
            expect('{');
            skip();
            if (peek() == '}') {
                i++;
            } else {
                while (true) {
                    skip();
                    String key = string();
                    skip();
                    expect(':');
                    skip();
                    out.put(key, value());
                    skip();
                    if (peek() == ',') {
                        i++;
                        continue;
                    }
                    expect('}');
                    break;
                }
            }
            skip();
            if (i != s.length()) {
                throw new IllegalArgumentException("text after the object");
            }
            return out;
        }

        private Object value() {
            char c = peek();
            if (c == '"') {
                return string();
            }
            for (String word : new String[]{"true", "false", "null"}) {
                if (s.startsWith(word, i)) {
                    i += word.length();
                    return word.equals("null") ? null : Boolean.valueOf(word);
                }
            }
            int start = i;
            while (i < s.length() && "+-.eE0123456789".indexOf(s.charAt(i)) >= 0) {
                i++;
            }
            if (start == i) {
                throw new IllegalArgumentException("not a flat value");
            }
            return Double.valueOf(s.substring(start, i));
        }

        private String string() {
            expect('"');
            StringBuilder out = new StringBuilder();
            while (true) {
                char c = next();
                if (c == '"') {
                    return out.toString();
                }
                if (c != '\\') {
                    out.append(c);
                    continue;
                }
                char e = next();
                switch (e) {
                    case '"': case '\\': case '/': out.append(e); break;
                    case 'b': out.append('\b'); break;
                    case 'f': out.append('\f'); break;
                    case 'n': out.append('\n'); break;
                    case 'r': out.append('\r'); break;
                    case 't': out.append('\t'); break;
                    case 'u':
                        out.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                        i += 4;
                        break;
                    default: throw new IllegalArgumentException("bad escape");
                }
            }
        }

        private void skip() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) {
                i++;
            }
        }

        private char peek() {
            if (i >= s.length()) {
                throw new IllegalArgumentException("ends early");
            }
            return s.charAt(i);
        }

        private char next() {
            char c = peek();
            i++;
            return c;
        }

        private void expect(char c) {
            if (next() != c) {
                throw new IllegalArgumentException("expected " + c);
            }
        }
    }

    // Putting it together

    /**
     * Relays found without being told where, best source first. The first source with an answer
     * wins. With a saved token only relays that proved they know it are returned (verified is
     * true), and nothing else is ever asked of the rest. Without one (a first setup) the hosts
     * that say hello are listed unverified, to show that a relay is near: nothing can be sent
     * to them.
     */
    static List<Found> find(List<String> saved, List<Source> sources, Probe probe, Predicate<String> allowed) {
        Login login = savedLogin(saved);
        String token = login == null ? null : login.token;
        int port = login == null ? RELAY_PORT : login.port;
        boolean secure = login != null && login.secure;
        for (Source source : sources) {
            List<Target> targets = new ArrayList<>();
            List<Target> given;
            try {
                given = source.targets(port);
            } catch (RuntimeException bad) {
                continue;
            }
            for (Target t : new LinkedHashSet<>(given)) {
                if (allowed.test(t.host)) {
                    targets.add(t);
                }
            }
            List<Found> found = probeAll(targets, secure, token, probe);
            if (!found.isEmpty()) {
                return found;
            }
        }
        return new ArrayList<>();
    }

    static List<Found> find(List<String> saved, List<Source> sources) {
        return find(saved, sources, (h, p, s, t) -> probeHello(h, p, s, t, PROBE_TIMEOUT_MS),
                RelayDiscovery::acceptable);
    }

    private static List<Found> probeAll(List<Target> targets, boolean secure, String token, Probe probe) {
        List<Found> found = new ArrayList<>();
        if (targets.isEmpty()) {
            return found;
        }
        ExecutorService pool = Executors.newFixedThreadPool(Math.min(PROBE_THREADS, targets.size()));
        try {
            List<Future<Answer>> answers = new ArrayList<>();
            for (Target t : targets) {
                answers.add(pool.submit(() -> probe.ask(t.host, t.port, secure, token)));
            }
            for (int i = 0; i < targets.size(); i++) {
                Answer a = null;
                try {
                    a = answers.get(i).get();
                } catch (Exception failed) {
                    // this one gave nothing
                }
                if (a != null) {
                    Found one = new Found(targets.get(i).host, targets.get(i).port, secure, a.name, a.verified);
                    one.join = a.join;
                    found.add(one);
                }
            }
        } finally {
            pool.shutdownNow();
        }
        return found;
    }
}
