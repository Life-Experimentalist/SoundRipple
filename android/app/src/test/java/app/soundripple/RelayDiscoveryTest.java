package app.soundripple;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * Tests for RelayDiscovery. No test library, so it runs with the JDK alone. From android/:
 *
 *   javac --release 17 -d OUT app/src/main/java/app/soundripple/RelayDiscovery.java
 *       app/src/test/java/app/soundripple/RelayDiscoveryTest.java
 *   java -cp OUT app.soundripple.RelayDiscoveryTest
 *
 * The relay here is a few lines on a loopback socket. It answers /hello the way relay/relay.py
 * does, or badly on purpose, and records every request so the tests can check that the token
 * is never sent.
 */
public class RelayDiscoveryTest {
    private static final String TOKEN = "unit-test-token-0123456789abcdef";
    private static int checks;
    private static int failures;

    private static void check(String what, boolean ok) {
        checks++;
        if (!ok) {
            failures++;
            System.out.println("FAIL: " + what);
        }
    }

    private static void same(String what, Object want, Object got) {
        checks++;
        if (!want.equals(got)) {
            failures++;
            System.out.println("FAIL: " + what + "\n  want: " + want + "\n  got:  " + got);
        }
    }

    /** A one-thread HTTP server that plays a relay in the given mode. */
    private static final class MockRelay implements AutoCloseable {
        final ServerSocket server;
        final String mode;
        final List<String> requests = new CopyOnWriteArrayList<>();
        private final Thread thread;

        MockRelay(String mode) throws IOException {
            this.mode = mode;
            this.server = new ServerSocket(0, 20, InetAddress.getByName("127.0.0.1"));
            this.thread = new Thread(this::serve);
            thread.setDaemon(true);
            thread.start();
        }

        int port() {
            return server.getLocalPort();
        }

        private void serve() {
            while (!server.isClosed()) {
                try (Socket s = server.accept()) {
                    s.setSoTimeout(2000);
                    handle(s);
                } catch (IOException ignored) {
                    // closed, or a client that left
                }
            }
        }

        private void handle(Socket s) throws IOException {
            InputStream in = s.getInputStream();
            StringBuilder head = new StringBuilder();
            while (!head.toString().endsWith("\r\n\r\n")) {
                int c = in.read();
                if (c < 0) {
                    break;
                }
                head.append((char) c);
            }
            String request = head.toString();
            requests.add(request);
            String host = "";
            String nonce = "";
            for (String line : request.split("\r\n")) {
                if (line.toLowerCase().startsWith("host:")) {
                    host = line.substring(5).trim();
                }
            }
            int n = request.indexOf("nonce=");
            if (n >= 0) {
                nonce = request.substring(n + 6, request.indexOf(' ', n));
            }
            String status = "200 OK";
            String body;
            switch (mode) {
                case "relay":
                    body = hello("SoundRipple relay", RelayDiscovery.proofFor(TOKEN, nonce, host));
                    break;
                case "noproof":
                    body = hello("SoundRipple relay", null);
                    break;
                case "wrongproof":
                    body = hello("SoundRipple relay", RelayDiscovery.proofFor("another-token-another-token-1", nonce, host));
                    break;
                case "otherhost":
                    body = hello("SoundRipple relay", RelayDiscovery.proofFor(TOKEN, nonce, "10.9.9.9:8765"));
                    break;
                case "old":
                    status = "426 Upgrade Required";
                    body = "Upgrade Required";
                    break;
                case "otherapp":
                    body = "{\"app\": \"something-else\", \"kind\": \"relay\", \"name\": \"x\"}";
                    break;
                case "junk":
                    body = "<html>hello</html>";
                    break;
                case "longname":
                    body = hello("  Living\u0000 room \n relay " + "x".repeat(80), RelayDiscovery.proofFor(TOKEN, nonce, host));
                    break;
                default:
                    throw new IllegalStateException(mode);
            }
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            OutputStream out = s.getOutputStream();
            out.write(("HTTP/1.1 " + status + "\r\nContent-Type: application/json\r\nContent-Length: " + bytes.length
                    + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
            out.write(bytes);
            out.flush();
        }

        private static String hello(String name, String proof) {
            String json = "{\"app\": \"soundripple\", \"kind\": \"relay\", \"name\": \""
                    + name.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n").replace("\u0000", "\\u0000")
                    + "\", \"version\": 3";
            return json + (proof == null ? "" : ", \"proof\": \"" + proof + "\"") + "}";
        }

        @Override
        public void close() throws IOException {
            server.close();
        }
    }

    private static RelayDiscovery.Answer ask(MockRelay relay, String token) {
        return RelayDiscovery.probeHello("127.0.0.1", relay.port(), false, token, 1500);
    }

    private static void testAcceptable() {
        for (String ok : new String[]{"10.0.0.1", "10.255.255.255", "172.16.0.1", "172.31.9.9", "192.168.1.20",
                "100.64.0.1", "100.100.1.2", "100.127.255.254"}) {
            check("acceptable " + ok, RelayDiscovery.acceptable(ok));
        }
        for (String no : new String[]{"8.8.8.8", "127.0.0.1", "169.254.1.1", "172.15.0.1", "172.32.0.1", "192.169.1.1",
                "100.63.0.1", "100.128.0.1", "0.0.0.0", "255.255.255.255", "example.com", "soundripple", "::1",
                "fd7a:115c:a1e0::1", "10.0.0", "10.0.0.1.1", "10.0.0.256", "10.0.0.-1", "10.0.0.1 ", "", " 10.0.0.1"}) {
            check("not acceptable '" + no + "'", !RelayDiscovery.acceptable(no));
        }
        check("null host", !RelayDiscovery.acceptable(null));
    }

    private static void testProbe() throws Exception {
        try (MockRelay relay = new MockRelay("relay")) {
            RelayDiscovery.Answer a = ask(relay, TOKEN);
            check("good relay answers", a != null && a.verified);
            same("name", "SoundRipple relay", a.name);
            check("no token: only listed", ask(relay, null) != null && !ask(relay, null).verified);
            check("the token is never sent", relay.requests.stream().noneMatch(r -> r.contains(TOKEN)));
            check("the Host header names what was dialed",
                    relay.requests.get(0).contains("\r\nHost: 127.0.0.1:" + relay.port() + "\r\n"));
            check("the nonce is long enough", relay.requests.get(0).matches("(?s)GET /hello\\?nonce=[0-9a-f]{32} HTTP/1.1.*"));
            check("a nonce is not reused", !relay.requests.get(0).split(" ")[1].equals(relay.requests.get(1).split(" ")[1]));
        }
        try (MockRelay relay = new MockRelay("noproof")) {
            check("no proof with a token gives nothing", ask(relay, TOKEN) == null);
            check("no proof, no token: listed", ask(relay, null) != null);
        }
        try (MockRelay relay = new MockRelay("wrongproof")) {
            check("wrong proof gives nothing", ask(relay, TOKEN) == null);
        }
        try (MockRelay relay = new MockRelay("otherhost")) {
            check("a proof for another host gives nothing", ask(relay, TOKEN) == null);
        }
        try (MockRelay relay = new MockRelay("old")) {
            check("an old relay (426) gives nothing", ask(relay, TOKEN) == null && ask(relay, null) == null);
        }
        try (MockRelay relay = new MockRelay("otherapp")) {
            check("another app gives nothing", ask(relay, null) == null);
        }
        try (MockRelay relay = new MockRelay("junk")) {
            check("junk gives nothing", ask(relay, TOKEN) == null);
        }
        try (MockRelay relay = new MockRelay("longname")) {
            RelayDiscovery.Answer a = ask(relay, TOKEN);
            check("clean name keeps the answer", a != null && a.verified);
            check("clean name is short and plain", a.name.length() <= RelayDiscovery.NAME_LENGTH
                    && a.name.startsWith("Living room relay x") && a.name.chars().noneMatch(Character::isISOControl));
        }
        int dead;
        try (MockRelay relay = new MockRelay("relay")) {
            dead = relay.port();
        }
        check("a closed port gives nothing", RelayDiscovery.probeHello("127.0.0.1", dead, false, TOKEN, 500) == null);
    }

    private static RelayDiscovery.Source fixed(int port, String... hosts) {
        return p -> {
            List<RelayDiscovery.Target> out = new ArrayList<>();
            for (String h : hosts) {
                out.add(new RelayDiscovery.Target(h, port));
            }
            return out;
        };
    }

    private static void testJoin() {
        String key = "d-0123456789ab." + "k".repeat(43);
        List<String> asked = new ArrayList<>();
        RelayDiscovery.Probe probe = (h, p, s, t) -> new RelayDiscovery.Answer("Den", false, !h.endsWith(".7"));
        RelayDiscovery.Asker asker = (h, p, n) -> {
            asked.add(h);
            return key;
        };
        RelayDiscovery.Joined joined = RelayDiscovery.joinHome(fixed(8765, "10.0.0.9", "10.0.0.7"),
                probe, asker, h -> true, "Phone");
        same("joins the one that offers", "ws://10.0.0.9:8765/?token=" + key, joined.line);
        check("two offering addresses: nothing is joined", RelayDiscovery.joinHome(
                fixed(8765, "10.0.0.9", "10.0.0.8"), probe, asker, h -> true, "Phone") == null);
        check("not on this network: nothing is joined", RelayDiscovery.joinHome(
                fixed(8765, "10.0.0.9"), probe, asker, h -> false, "Phone") == null);
        same("only the joined relay was asked", Arrays.asList("10.0.0.9"), asked);
    }

    private static void testFind() throws Exception {
        String saved = "ws://10.1.1.1:9999/?token=" + RelayDiscovery.quote(TOKEN);
        // a probe that records what it was asked
        List<String> asked = Collections.synchronizedList(new ArrayList<>());
        RelayDiscovery.Probe probe = (h, p, s, t) -> {
            asked.add(h + ":" + p + ":" + s + ":" + t);
            return h.equals("10.0.0.9") ? new RelayDiscovery.Answer("Den", t != null) : null;
        };
        List<RelayDiscovery.Source> sources = Arrays.asList(
                fixed(1, "8.8.8.8", "127.0.0.1", "10.0.0.8"),
                fixed(2, "10.0.0.9", "10.0.0.9", "100.64.1.1"),
                fixed(3, "10.0.0.7"));
        List<RelayDiscovery.Found> found = RelayDiscovery.find(Arrays.asList(saved), sources, probe,
                RelayDiscovery::acceptable);
        same("one answer", 1, found.size());
        same("first source with an answer wins", "10.0.0.9", found.get(0).host);
        check("verified when a token is held", found.get(0).verified);
        same("port comes from the source", 2, found.get(0).port);
        check("public and loopback hosts are never asked", asked.stream().noneMatch(a -> a.startsWith("8.8.8.8")
                || a.startsWith("127.0.0.1")));
        check("the third source is not used", asked.stream().noneMatch(a -> a.startsWith("10.0.0.7")));
        check("duplicate targets are asked once", asked.stream().filter(a -> a.startsWith("10.0.0.9")).count() == 1);
        check("the saved token is passed to the probe", asked.stream().anyMatch(a -> a.endsWith(":" + TOKEN)));
        asked.clear();
        RelayDiscovery.find(Arrays.asList(saved), Arrays.asList((RelayDiscovery.Source) p -> Arrays.asList(
                new RelayDiscovery.Target("10.0.0.4", p))), probe, RelayDiscovery::acceptable);
        same("a source is told the saved port", "10.0.0.4:9999:false:" + TOKEN, asked.get(0));
        asked.clear();
        RelayDiscovery.find(new ArrayList<>(), Arrays.asList((RelayDiscovery.Source) p -> Arrays.asList(
                new RelayDiscovery.Target("10.0.0.4", p))), probe, RelayDiscovery::acceptable);
        same("without a login the default port is asked", "10.0.0.4:8765:false:null", asked.get(0));

        asked.clear();
        found = RelayDiscovery.find(new ArrayList<>(), sources, probe, RelayDiscovery::acceptable);
        same("no token: still listed", 1, found.size());
        check("no token: not verified", !found.get(0).verified);
        check("no token: no token handed to the probe", asked.stream().allMatch(a -> a.endsWith(":null")));

        found = RelayDiscovery.find(new ArrayList<>(), Arrays.asList(fixed(1, "10.0.0.5")), probe,
                RelayDiscovery::acceptable);
        check("nothing found is an empty list", found.isEmpty());

        RelayDiscovery.Source broken = p -> {
            throw new IllegalStateException("no network");
        };
        found = RelayDiscovery.find(new ArrayList<>(), Arrays.asList(broken, fixed(2, "10.0.0.9")), probe,
                RelayDiscovery::acceptable);
        same("a failing source is skipped", 1, found.size());

        // end to end against the mock, over loopback, with the filter opened for the test only
        try (MockRelay good = new MockRelay("relay"); MockRelay liar = new MockRelay("wrongproof")) {
            String line = "ws://127.0.0.1:" + good.port() + "/?token=" + RelayDiscovery.quote(TOKEN);
            found = RelayDiscovery.find(Arrays.asList(line), Arrays.asList(fixed(good.port(), "127.0.0.1")),
                    (h, p, s, t) -> RelayDiscovery.probeHello(h, p, s, t, 1500), h -> true);
            check("end to end: the real relay is verified", found.size() == 1 && found.get(0).verified);
            found = RelayDiscovery.find(Arrays.asList(line), Arrays.asList(fixed(liar.port(), "127.0.0.1")),
                    (h, p, s, t) -> RelayDiscovery.probeHello(h, p, s, t, 1500), h -> true);
            check("end to end: a relay that cannot prove it is dropped", found.isEmpty());
            check("end to end: the liar never saw the token", liar.requests.stream().noneMatch(r -> r.contains(TOKEN)));
        }
    }

    private static void testLinks() {
        String link = "soundripple://setup?v=1&token=ab%2Bc%2Fd&tls=0&host=10.0.0.5:8765&host=100.64.0.7:8765";
        List<String> lines = RelayDiscovery.parseSetupLink(link);
        same("two lines", 2, lines.size());
        same("first line", "ws://10.0.0.5:8765/?token=ab%2Bc%2Fd", lines.get(0));
        same("second line", "ws://100.64.0.7:8765/?token=ab%2Bc%2Fd", lines.get(1));
        same("tls", "wss://10.0.0.5:8765/?token=abc",
                RelayDiscovery.parseSetupLink("soundripple://setup?v=1&token=abc&tls=1&host=10.0.0.5:8765").get(0));
        same("padded link", 1, RelayDiscovery.parseSetupLink("  " + link.replace("&host=100.64.0.7:8765", "") + " \n").size());
        for (String bad : new String[]{"", "https://x", "soundripple://setup", "soundripple://setup?v=2&token=a&host=10.0.0.1:1",
                "soundripple://setup?v=1&host=10.0.0.1:8765", "soundripple://setup?v=1&token=a",
                "soundripple://setup?v=1&token=a&host=nope", "soundripple://setup?v=1&token=a&host=10.0.0.1:99999",
                "soundripple://setup?v=1&token=a&host=10.0.0.1:0", "soundripple://setup?v=1&token=a&host=10.0.0.1:8765/x?y",
                "soundripple://setup?v=1&token=%ZZ&host=10.0.0.1:8765", "soundripple://other?v=1&token=a&host=10.0.0.1:8765"}) {
            check("bad link '" + bad + "'", RelayDiscovery.parseSetupLink(bad) == null);
        }
        check("null link", RelayDiscovery.parseSetupLink(null) == null);

        String text = "ws://10.0.0.9:8765/?token=old\n\n" + link.replace("&host=100.64.0.7:8765", "") + "\nplain words";
        same("expand keeps other lines, blank ones too", "ws://10.0.0.9:8765/?token=old\n\n"
                + "ws://10.0.0.5:8765/?token=ab%2Bc%2Fd\nplain words", RelayDiscovery.expandSetupLinks(text));
        same("expand of a lone blank first line", "\nws://10.0.0.5:8765/?token=ab%2Bc%2Fd",
                RelayDiscovery.expandSetupLinks("\n" + link.replace("&host=100.64.0.7:8765", "")));
        same("expand leaves a bad link alone", "soundripple://setup?v=9", RelayDiscovery.expandSetupLinks("soundripple://setup?v=9"));
        same("expand with CRLF", "a\nb", RelayDiscovery.expandSetupLinks("a\r\nb"));

        same("merge puts new first and drops the old token for the same host",
                "ws://10.0.0.5:8765/?token=new\nws://10.0.0.9:8765/?token=keep",
                RelayDiscovery.mergeLines(Arrays.asList("ws://10.0.0.5:8765/?token=new"),
                        "ws://10.0.0.5:8765/?token=old\nws://10.0.0.9:8765/?token=keep\n"));
        same("merge into nothing", "ws://10.0.0.5:8765/?token=new",
                RelayDiscovery.mergeLines(Arrays.asList("ws://10.0.0.5:8765/?token=new"), ""));
        same("merge keeps a host at another port", 2,
                RelayDiscovery.mergeLines(Arrays.asList("ws://10.0.0.5:8765/?token=new"), "ws://10.0.0.5:9000/?token=x")
                        .split("\n").length);
        same("merge matches host case-insensitively", 1,
                RelayDiscovery.mergeLines(Arrays.asList("ws://Relay.example:8765/?token=n"), "wss://relay.example:8765/?token=o")
                        .split("\n").length);
    }

    private static void testLogin() {
        RelayDiscovery.Login login = RelayDiscovery.savedLogin(Arrays.asList(
                "ws://10.0.0.5:8765/", "wss://relay.example:9443/?token=a%2Bb", "ws://10.0.0.6:1/?token=zzz"));
        check("login found", login != null);
        same("login token decoded", "a+b", login.token);
        same("login port", 9443, login.port);
        check("login secure", login.secure);
        check("no token, no login", RelayDiscovery.savedLogin(Arrays.asList("ws://10.0.0.5:8765/", "junk", "")) == null);
        same("port defaults", 8765, RelayDiscovery.savedLogin(Arrays.asList("ws://soundripple/?token=t")).port);
        same("address line", "wss://10.0.0.5:9/?token=a%2Bb", RelayDiscovery.addressLine(
                new RelayDiscovery.Found("10.0.0.5", 9, true, "n", true), "a+b"));
        same("hostOf", "10.0.0.5", RelayDiscovery.hostOf("ws://10.0.0.5:8765/?token=t"));
        same("hostPort lower case", "relay.example:8765", RelayDiscovery.hostPort("WSS://Relay.Example:8765/?token=t"));
    }

    private static void testJson() {
        check("flat object", "x".equals(RelayDiscovery.parseFlatJson("{\"a\": \"x\", \"b\": 3, \"c\": true, \"d\": null}").get("a")));
        check("empty object", RelayDiscovery.parseFlatJson("{}") != null);
        check("escape", "a\"b\n\u00e9".equals(RelayDiscovery.parseFlatJson("{\"k\": \"a\\\"b\\n\\u00e9\"}").get("k")));
        for (String bad : new String[]{"", "[]", "{", "{\"a\": }", "{\"a\": 1} x", "{\"a\": [1]}", "{\"a\": {\"b\": 1}}", "<html>", "{\"a\" 1}"}) {
            check("bad json '" + bad + "'", RelayDiscovery.parseFlatJson(bad) == null);
        }
    }

    private static void testNames() {
        same("trim and collapse", "a b c", RelayDiscovery.cleanName("  a \t b\n c "));
        same("controls dropped", "ab", RelayDiscovery.cleanName("a\u0000b"));
        same("empty", "", RelayDiscovery.cleanName(null));
        same("short", RelayDiscovery.NAME_LENGTH, RelayDiscovery.cleanName("y".repeat(100)).length());
    }

    public static void main(String[] args) throws Exception {
        testAcceptable();
        testJson();
        testNames();
        testLinks();
        testLogin();
        testProbe();
        testJoin();
        testFind();
        System.out.println(checks + " checks, " + failures + " failed");
        System.exit(failures == 0 ? 0 : 1);
    }
}
