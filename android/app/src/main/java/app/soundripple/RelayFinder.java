package app.soundripple;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * Finds the relay on the network the phone is on: the name "soundripple" (a VPN with its own
 * DNS, such as Tailscale MagicDNS, answers it), then the mDNS service the relay announces. The
 * rules about what is asked and what is believed are in RelayDiscovery. Blocks, so not for the
 * main thread. Needs no permission beyond the ones the app has.
 */
final class RelayFinder {
    private static final String SERVICE_TYPE = "_soundripple._tcp.";
    private static final long NAME_WAIT_MS = 2000;
    private static final long BROWSE_MS = 3500;
    private static final long RESOLVE_MS = 1500;
    private static final long QUIET_MS = 300;

    private RelayFinder() {
    }

    /** Relays found, verified when the saved addresses hold a token. Empty when there are none. */
    static List<RelayDiscovery.Found> find(Context context, List<String> saved) {
        Context app = context.getApplicationContext();
        return RelayDiscovery.find(saved, Arrays.<RelayDiscovery.Source>asList(
                port -> byName(port),
                port -> byMdns(app)));
    }

    /**
     * Joins the relay on the Wi-Fi or Ethernet the phone is on, or null. Never over mobile data
     * or a VPN: the sockets are tied to the local network, and only addresses in its own subnet
     * are asked.
     */
    static RelayDiscovery.Joined join(Context context, String deviceName) {
        return join(context, deviceName, null);
    }

    /** As above, but only the relay at `only`: the one a person tapped. */
    @SuppressWarnings("deprecation") // getAllNetworks: needed to look underneath a VPN.
    static RelayDiscovery.Joined join(Context context, String deviceName, String only) {
        Context app = context.getApplicationContext();
        ConnectivityManager cm = app.getSystemService(ConnectivityManager.class);
        for (Network network : cm.getAllNetworks()) {
            NetworkCapabilities c = cm.getNetworkCapabilities(network);
            LinkProperties link = cm.getLinkProperties(network);
            if (c == null || link == null || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                    || !(c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) {
                continue;
            }
            RelayDiscovery.Joined joined = RelayDiscovery.joinHome(port -> byMdns(app),
                    (h, p, s, t) -> RelayDiscovery.probeHello(h, p, s, t,
                            RelayDiscovery.PROBE_TIMEOUT_MS, network.getSocketFactory()),
                    (h, p, n) -> RelayDiscovery.askToJoin(h, p, n, 3000, network.getSocketFactory()),
                    host -> (only == null || only.equals(host))
                            && RelayDiscovery.acceptable(host) && onLink(link, host), deviceName);
            if (joined != null) {
                return joined;
            }
        }
        return null;
    }

    private static boolean onLink(LinkProperties link, String host) {
        byte[] other;
        try {
            other = InetAddress.getByName(host).getAddress();  // a literal address: no lookup
        } catch (java.net.UnknownHostException bad) {
            return false;
        }
        for (LinkAddress mine : link.getLinkAddresses()) {
            byte[] own = mine.getAddress().getAddress();
            int bits = mine.getPrefixLength();
            if (own.length != 4 || other.length != 4 || bits < 8) {
                continue;
            }
            int mask = -1 << (32 - bits);
            if ((java.nio.ByteBuffer.wrap(own).getInt() & mask) == (java.nio.ByteBuffer.wrap(other).getInt() & mask)) {
                return true;
            }
        }
        return false;
    }

    /**
     * What the name points to, IPv4 only, within a short time: a name nobody knows can be slow to
     * fail. The bare name comes first so that the network's search domain applies, which is how a
     * VPN's own DNS finds a short name; the form with a dot is tried if that fails.
     */
    private static List<RelayDiscovery.Target> byName(int port) {
        List<RelayDiscovery.Target> out = new ArrayList<>();
        InetAddress[][] answer = new InetAddress[1][];
        Thread lookup = new Thread(() -> {
            for (String name : new String[]{RelayDiscovery.WELL_KNOWN_NAME, RelayDiscovery.WELL_KNOWN_NAME + "."}) {
                try {
                    answer[0] = InetAddress.getAllByName(name);
                    return;
                } catch (Exception none) {
                    // no such name
                }
            }
        }, "relay-name");
        lookup.setDaemon(true);
        lookup.start();
        try {
            lookup.join(NAME_WAIT_MS);
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
            return out;
        }
        InetAddress[] found = answer[0];
        if (found != null) {
            for (InetAddress a : found) {
                if (a instanceof Inet4Address) {
                    out.add(new RelayDiscovery.Target(a.getHostAddress(), port));
                }
            }
        }
        return out;
    }

    /**
     * The relays announcing _soundripple._tcp, IPv4 only, at the port they announce. Services
     * are resolved one at a time, which is all Android before 14 allows.
     */
    @SuppressWarnings("deprecation")
    private static List<RelayDiscovery.Target> byMdns(Context context) {
        List<RelayDiscovery.Target> out = new ArrayList<>();
        NsdManager nsd = (NsdManager) context.getSystemService(Context.NSD_SERVICE);
        if (nsd == null) {
            return out;
        }
        LinkedBlockingQueue<NsdServiceInfo> seen = new LinkedBlockingQueue<>();
        NsdManager.DiscoveryListener listener = new NsdManager.DiscoveryListener() {
            @Override
            public void onServiceFound(NsdServiceInfo info) {
                seen.offer(info);
            }

            @Override
            public void onServiceLost(NsdServiceInfo info) {
            }

            @Override
            public void onDiscoveryStarted(String type) {
            }

            @Override
            public void onDiscoveryStopped(String type) {
            }

            @Override
            public void onStartDiscoveryFailed(String type, int code) {
            }

            @Override
            public void onStopDiscoveryFailed(String type, int code) {
            }
        };
        try {
            nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, listener);
        } catch (RuntimeException refused) {
            return out;
        }
        try {
            long deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(BROWSE_MS);
            while (System.nanoTime() < deadline) {
                NsdServiceInfo info = seen.poll(QUIET_MS, TimeUnit.MILLISECONDS);
                if (info == null) {
                    if (out.isEmpty()) {
                        continue;
                    }
                    break;  // something answered and nothing more is coming in
                }
                resolve(nsd, info, out);
            }
        } catch (InterruptedException stop) {
            Thread.currentThread().interrupt();
        } finally {
            try {
                nsd.stopServiceDiscovery(listener);
            } catch (RuntimeException already) {
                // never started, or already stopped
            }
        }
        return out;
    }

    @SuppressWarnings("deprecation")
    private static void resolve(NsdManager nsd, NsdServiceInfo info, List<RelayDiscovery.Target> out)
            throws InterruptedException {
        CountDownLatch done = new CountDownLatch(1);
        List<RelayDiscovery.Target> got = new ArrayList<>();
        try {
            nsd.resolveService(info, new NsdManager.ResolveListener() {
                @Override
                public void onResolveFailed(NsdServiceInfo failed, int code) {
                    done.countDown();
                }

                @Override
                public void onServiceResolved(NsdServiceInfo resolved) {
                    InetAddress host = resolved.getHost();
                    if (host instanceof Inet4Address && resolved.getPort() > 0) {
                        synchronized (got) {
                            got.add(new RelayDiscovery.Target(host.getHostAddress(), resolved.getPort()));
                        }
                    }
                    done.countDown();
                }
            });
        } catch (RuntimeException refused) {
            return;
        }
        done.await(RESOLVE_MS, TimeUnit.MILLISECONDS);
        synchronized (got) {
            out.addAll(got);
        }
    }
}
