# SoundRipple FAQ

Short answers to questions people ask about speakers, pairing and the app's first start. For setting up a relay, see [SETUP.md](SETUP.md). For the full details, see the [README](../README.md).

## What does "Relay default" mean?

The relay can be started with its own list of speakers (the `--target` option). "Relay default" means the app picked no speaker of its own, so the relay plays on that list. You get it when you open the Speakers screen and tick nothing.

This only applies when you cast through a relay. In "This phone (no relay)" mode there is no relay list, so there is no default, and you pick the speakers yourself. A relay started without any `--target` has no default either, so with nothing ticked it has nothing to play on.

## I have two HomePods. Do I pick both, or is one enough?

It depends on how they are set up. If you made them a stereo pair in Apple's Home app, AirPlay shows the pair as one speaker, so picking that one is enough. We have not tried this with real HomePods.

If they are not paired that way, one pick plays on one HomePod. Picking both sends the same sound to each as two separate streams. Several speakers play at once, but they are not sample-accurate with each other, so you may hear a slight echo or drift between the two. We have not tried this with two real HomePods either.

## Do I have to pair with my Apple TV before I can cast to it?

Sometimes. Some receivers, an Apple TV for example, refuse a stream until you pair once with a code shown on the TV's screen. Whether yours asks depends on the receiver and its AirPlay settings. HomePods do not need pairing.

With a relay, you pair once with `pair.py` on the relay computer (see [Apple TV and pairing](SETUP.md#apple-tv-and-pairing)). In the Android app's "This phone (no relay)" mode, tap a speaker that needs pairing and type the code it shows. This has only been tried with fakes in automated tests, never on a real phone or a real TV, so treat it as unconfirmed.

## What is the point of casting to an Apple TV instead of a HomePod?

An Apple TV is an AirPlay receiver too, so SoundRipple can send sound to it the same way. The sound then plays through whatever the Apple TV is connected to, such as a TV or a soundbar. If that is where you want to listen, pick it. If you want sound in a room that has only a HomePod, pick the HomePod.

## Can I cast to a Mac?

We do not know. Casting to a Mac has not been tried or confirmed in this project, so we cannot say it works or that it does not. If you try it, a note on what happened would help.

## Why does the app wait a bit when it starts?

In "This phone (no relay)" mode the app runs the relay code inside itself, using Python and pyatv (through Chaquopy). It has to start Python and then scan the network for speakers, and that takes a couple of seconds. We have not measured how long each part takes.

When the scan is done, the Speakers button shows how many speakers were found. If something fails, the app also says whether Python and pyatv started, and shows the error. The maker plays sound this way regularly. Pairing a speaker from this mode has not been tried on real hardware.
