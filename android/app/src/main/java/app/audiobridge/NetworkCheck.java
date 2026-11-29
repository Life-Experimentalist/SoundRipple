package app.audiobridge;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.util.Log;

import java.util.ArrayList;
import java.util.List;

/** Reads the phone's networks and asks NetPolicy whether casting may use them. */
final class NetworkCheck {
    private NetworkCheck() {
    }

    @SuppressWarnings("deprecation") // getAllNetworks: needed to look underneath a VPN.
    static NetPolicy.Verdict check(Context context) {
        try {
            ConnectivityManager cm = context.getSystemService(ConnectivityManager.class);
            List<NetPolicy.Net> nets = new ArrayList<>();
            Network active = cm.getActiveNetwork();
            NetworkCapabilities caps = active == null ? null : cm.getNetworkCapabilities(active);
            if (caps != null && !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                nets.add(describe(caps));
            } else {
                // A VPN counts as metered by default since Android 10, so it says nothing
                // about the cost. Look at the networks it runs over instead.
                for (Network network : cm.getAllNetworks()) {
                    NetworkCapabilities c = cm.getNetworkCapabilities(network);
                    if (c != null && !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                            && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                        nets.add(describe(c));
                    }
                }
            }
            boolean mobileAllowed = context.getSharedPreferences(CaptureService.PREFS, Context.MODE_PRIVATE)
                    .getBoolean(CaptureService.PREF_MOBILE, false);
            boolean saver = cm.getRestrictBackgroundStatus()
                    == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED;
            return NetPolicy.decide(nets, mobileAllowed, saver);
        } catch (RuntimeException e) {
            // Cannot tell, so do not block. Some Android 11 builds throw here.
            Log.w("AudioBridge", "Cannot read the network state", e);
            return NetPolicy.Verdict.ALLOWED;
        }
    }

    /** For "This phone (no relay)": whether the phone is on a network that can hold speakers. */
    @SuppressWarnings("deprecation") // getAllNetworks, see below.
    static NetPolicy.Verdict checkDirect(Context context) {
        try {
            ConnectivityManager cm = context.getSystemService(ConnectivityManager.class);
            List<NetPolicy.Net> nets = new ArrayList<>();
            // All of them: a Wi-Fi without internet is not the active one while mobile data works.
            for (Network network : cm.getAllNetworks()) {
                NetworkCapabilities c = cm.getNetworkCapabilities(network);
                if (c != null && !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                    nets.add(describe(c));
                }
            }
            return NetPolicy.decideDirect(nets);
        } catch (RuntimeException e) {
            Log.w("AudioBridge", "Cannot read the network state", e);
            return NetPolicy.Verdict.ALLOWED;
        }
    }

    private static NetPolicy.Net describe(NetworkCapabilities c) {
        NetPolicy.Kind kind = c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ? NetPolicy.Kind.WIFI_OR_ETHERNET
                : c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? NetPolicy.Kind.CELLULAR
                : NetPolicy.Kind.OTHER;
        return new NetPolicy.Net(kind,
                c.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED),
                !c.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED));
    }
}
