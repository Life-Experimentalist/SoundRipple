package app.audiobridge;

import java.util.regex.Pattern;

/**
 * The picture and plain name for a speaker, chosen from the model code the relay reports. The
 * same list as DEVICE_KINDS in windows/ui/app.js.
 */
final class DeviceKind {
    final int icon;
    final String name;
    private final Pattern model;

    private DeviceKind(String model, int icon, String name) {
        this.model = Pattern.compile(model);
        this.icon = icon;
        this.name = name;
    }

    /** The first match wins, so the narrow patterns come before the wide one. */
    private static final DeviceKind[] KINDS = {
            new DeviceKind("^AudioAccessory(Single)?5,", R.drawable.ic_device_homepod_mini, "HomePod mini"),
            new DeviceKind("^AudioAccessory6,", R.drawable.ic_device_homepod, "HomePod (2nd generation)"),
            new DeviceKind("^AudioAccessory", R.drawable.ic_device_homepod, "HomePod"),
            new DeviceKind("^AppleTV", R.drawable.ic_device_appletv, "Apple TV"),
            new DeviceKind("^(i?Mac|MacBook)", R.drawable.ic_device_computer, "Mac"),
            new DeviceKind("^AirPort", R.drawable.ic_device_speaker, "AirPort Express"),
    };

    private static final DeviceKind OTHER =
            new DeviceKind("", R.drawable.ic_device_speaker, "AirPlay speaker");

    static DeviceKind of(String code) {
        for (DeviceKind kind : KINDS) {
            if (kind.model.matcher(code).find()) {
                return kind;
            }
        }
        return OTHER;
    }
}
