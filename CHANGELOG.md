# Changelog

Android and Windows are versioned separately (the Android app currently builds `versionCode`/`versionName`; the Windows app has its own `VERSION` string), so an entry says which one it's about. Entries start here, at the point this file was added; earlier history is in the git log, not reconstructed here.

## Android 1.22

- Simpler main screen, with the less used options in an Advanced section.
- A relay found on the network can be used with one tap.
- Speaker volume slider.
- Changing which app is cast applies to a running cast.
- "Silence this phone" turns the media volume down to one step instead of muting, so other apps can still be heard faintly.

## Android 1.21

- A switch chooses whether casting carries on after the app is closed.

## Android 1.20, Windows 1.12

- Several speakers chosen by one sender are fed from a shared audio feed, to keep them in step.
- Speakers that still need pairing are blocked from being picked.
- Windows: taskbar and Start menu icons fixed.

## Android 1.19

- The app can join a relay on the home network by itself, without typing the token.

## Android 1.18

- Casting one chosen app no longer switches to all apps. Before, if that app was silent for 4 seconds after Start while another one played, everything was sent.
- Not yet tried on a phone.

## Android 1.17

- With a relay: the app looks for it by the name `soundripple` and by mDNS when it opens, and shows "Relay found". If a token is already saved and the relay proves it knows it, one tap on Connect adds the address and starts casting. Without a saved token the relay is only named.
- A setup link (`soundripple://setup...`) can be opened on the phone or pasted into the address box. An opened link asks before it saves anything.
- Tried with automated tests against a stand-in relay. Not yet tried on a phone, over a VPN or against a real relay.

## Android 1.16

- Closes a small race at the end of a cast where the phone could be left muted after "Silence this phone". Otherwise the same as 1.15. On an emulator the capture received the same level with the stream muted as unmuted; not yet tried on a phone.

## Android 1.15

- "Silence this phone while casting" now mutes the phone's media sound instead of setting its volume to 0, so the volume slider keeps its level. Other apps' media on the phone is still silenced while casting. Not yet tried on a phone: whether casting still gets sound while the stream is muted.

## Android 1.14

- In This phone (no relay) mode, a speaker that needs pairing can be paired from the speaker list: tap it, type the code, long-press a paired row to forget it. Tried only with fakes in automated tests, never on a real phone or a real TV.
- Discovery, the relay's token checks and `wss://` support were hardened: see the Windows-side relay notes in the README for the token length minimum and the wrong-token limit, both of which also apply to this mode's built-in relay code.

## Android 1.13

- Renamed from AudioBridge to SoundRipple.

## Android 1.12

- Settings button, a wallpaper-colour-based theme switch, simpler speaker search text, hidden project links.

## Windows 1.11

- Share debug log, a smaller download, no longer showing a bad address in full.

Older changes are not individually listed here; see `git log` for the full history of either app.
