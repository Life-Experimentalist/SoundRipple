package app.audiobridge;

import java.util.List;

/**
 * Whether the network the audio would leave on may be used for casting. Plain Java, no
 * Android classes, so it can be tested without a device.
 */
final class NetPolicy {
    enum Verdict { ALLOWED, MOBILE_NOT_ALLOWED, DATA_SAVER, NO_LOCAL_NETWORK }

    enum Kind { WIFI_OR_ETHERNET, CELLULAR, OTHER }

    /** A network with internet capability that is not a VPN. */
    static final class Net {
        final Kind kind;
        /** Android has confirmed that the internet is reachable through it. */
        final boolean validated;
        final boolean metered;

        Net(Kind kind, boolean validated, boolean metered) {
            this.kind = kind;
            this.validated = validated;
            this.metered = metered;
        }
    }

    private NetPolicy() {
    }

    /**
     * "This phone (no relay)": the speakers have to be on the phone's own network, so what
     * counts is being on Wi-Fi or Ethernet. Internet access and metering do not matter,
     * since the audio stays on that network.
     */
    static Verdict decideDirect(List<Net> nets) {
        for (Net n : nets) {
            if (n.kind == Kind.WIFI_OR_ETHERNET) {
                return Verdict.ALLOWED;
            }
        }
        return Verdict.NO_LOCAL_NETWORK;
    }

    /**
     * Picks the network to judge: working Wi-Fi or Ethernet, else cellular, else whatever
     * is there. A Wi-Fi without working internet does not win over cellular, because Android
     * sends the traffic over cellular then. Nothing to judge means allowed.
     *
     * Wi-Fi or Ethernet that is not metered is always allowed. Everything else needs the
     * user's switch, and is still refused while Data Saver restricts the app. Cellular
     * counts as mobile data even if the carrier reports it as not metered.
     */
    static Verdict decide(List<Net> nets, boolean mobileAllowed, boolean dataSaverRestricts) {
        Net lan = null;
        Net cellular = null;
        Net idleLan = null;
        Net other = null;
        for (Net n : nets) {
            if (n.kind == Kind.CELLULAR) {
                cellular = n;
            } else if (n.kind == Kind.OTHER) {
                other = n;
            } else if (n.validated) {
                // With several, one that is not metered is enough.
                if (lan == null || !n.metered) {
                    lan = n;
                }
            } else if (idleLan == null || !n.metered) {
                idleLan = n;
            }
        }
        Net judged = lan != null ? lan : cellular != null ? cellular : idleLan != null ? idleLan : other;
        if (judged == null || (judged.kind != Kind.CELLULAR && !judged.metered)) {
            return Verdict.ALLOWED;
        }
        if (!mobileAllowed) {
            return Verdict.MOBILE_NOT_ALLOWED;
        }
        // Data Saver only restricts metered networks.
        return dataSaverRestricts && judged.metered ? Verdict.DATA_SAVER : Verdict.ALLOWED;
    }
}
