package app.audiobridge;

import java.util.Arrays;

/**
 * Tests for NetPolicy. No test library, so it runs with the JDK alone. From android/:
 *
 *   javac -d OUT app/src/main/java/app/audiobridge/NetPolicy.java
 *       app/src/test/java/app/audiobridge/NetPolicyTest.java
 *   java -cp OUT app.audiobridge.NetPolicyTest
 */
public class NetPolicyTest {
    private static int checks;
    private static int failures;

    private static NetPolicy.Net wifi(boolean validated, boolean metered) {
        return new NetPolicy.Net(NetPolicy.Kind.WIFI_OR_ETHERNET, validated, metered);
    }

    private static NetPolicy.Net cell(boolean metered) {
        return new NetPolicy.Net(NetPolicy.Kind.CELLULAR, true, metered);
    }

    private static NetPolicy.Net other(boolean metered) {
        return new NetPolicy.Net(NetPolicy.Kind.OTHER, true, metered);
    }

    /** Checks the three setting combinations that matter, whatever the order of the networks. */
    private static void check(String name, NetPolicy.Verdict off, NetPolicy.Verdict on,
                              NetPolicy.Verdict onWithSaver, NetPolicy.Net... nets) {
        NetPolicy.Net[] reversed = new NetPolicy.Net[nets.length];
        for (int i = 0; i < nets.length; i++) {
            reversed[i] = nets[nets.length - 1 - i];
        }
        for (NetPolicy.Net[] order : Arrays.asList(nets, reversed)) {
            expect(name + ", switch off", off, NetPolicy.decide(Arrays.asList(order), false, false));
            // With the switch off, Data Saver changes nothing.
            expect(name + ", switch off, saver", off, NetPolicy.decide(Arrays.asList(order), false, true));
            expect(name + ", switch on", on, NetPolicy.decide(Arrays.asList(order), true, false));
            expect(name + ", switch on, saver", onWithSaver, NetPolicy.decide(Arrays.asList(order), true, true));
        }
    }

    /** "This phone (no relay)": no switch changes the answer, only being on Wi-Fi or Ethernet. */
    private static void checkDirect(String name, NetPolicy.Verdict wanted, NetPolicy.Net... nets) {
        expect(name + ", direct", wanted, NetPolicy.decideDirect(Arrays.asList(nets)));
    }

    private static void expect(String name, NetPolicy.Verdict wanted, NetPolicy.Verdict got) {
        checks++;
        if (wanted != got) {
            failures++;
            System.out.println("FAIL " + name + ": wanted " + wanted + ", got " + got);
        }
    }

    public static void main(String[] args) {
        NetPolicy.Verdict yes = NetPolicy.Verdict.ALLOWED;
        NetPolicy.Verdict no = NetPolicy.Verdict.MOBILE_NOT_ALLOWED;
        NetPolicy.Verdict saver = NetPolicy.Verdict.DATA_SAVER;

        check("nothing known", yes, yes, yes);
        check("home Wi-Fi", yes, yes, yes, wifi(true, false));
        check("home Wi-Fi with cellular up", yes, yes, yes, wifi(true, false), cell(true));
        check("LAN without internet, nothing else", yes, yes, yes, wifi(false, false));
        check("hotspot", no, yes, saver, wifi(true, true));
        check("hotspot with cellular up", no, yes, saver, wifi(true, true), cell(true));
        check("metered Wi-Fi without internet, nothing else", no, yes, saver, wifi(false, true));
        check("cellular", no, yes, saver, cell(true));
        check("cellular reported unmetered", no, yes, yes, cell(false));
        check("dead Wi-Fi while cellular carries the traffic", no, yes, saver, wifi(false, false), cell(true));
        check("one unmetered of two", yes, yes, yes, wifi(true, true), wifi(true, false));
        check("other kind, metered", no, yes, saver, other(true));
        check("other kind, unmetered", yes, yes, yes, other(false));
        check("cellular wins over another kind", no, yes, saver, other(false), cell(true));

        NetPolicy.Verdict noLan = NetPolicy.Verdict.NO_LOCAL_NETWORK;
        checkDirect("nothing known", noLan);
        checkDirect("home Wi-Fi", yes, wifi(true, false));
        checkDirect("Wi-Fi without internet while cellular is up", yes, cell(true), wifi(false, false));
        checkDirect("metered hotspot", yes, wifi(true, true));
        checkDirect("cellular only", noLan, cell(false));
        checkDirect("cellular and another kind", noLan, cell(true), other(false));

        System.out.println(checks + " checks, " + failures + " failed");
        if (failures > 0) {
            System.exit(1);
        }
    }
}
