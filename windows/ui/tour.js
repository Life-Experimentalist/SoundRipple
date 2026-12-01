"use strict";

// The guided tour of the main screen, drawn by Driver.js (vendor/driverjs, MIT).
// It shows on the first start and again from "Take the tour".
// Driver.js reads titles and descriptions as HTML, so keep them fixed text.
// The speaker dialog opens above everything, so the tour cannot point inside it:
// the Speakers step explains it instead.
const TOUR_STEPS = [
  { title: "Welcome to SoundRipple",
    description: "It plays this PC's sound on your AirPlay speakers. This short tour shows what each part does." },
  { at: "#send-card", title: "Send through",
    description: "Auto suits most people. It uses your relay when one answers, and otherwise this PC sends the sound itself." },
  { at: "#relay-fields", title: "Relay addresses",
    description: "A relay is SoundRipple running on another computer. If you do not run one, leave this empty and use Auto or This PC." },
  { at: "#source-card", title: "Audio source",
    description: "Which sound output of this PC gets copied. The first choice follows whatever Windows is using." },
  { at: "#speakers-card", title: "Speakers",
    description: "Choose speakers lists what was found, each with its picture. Tick one or several, then Save. When this PC sends the sound itself, a speaker that needs pairing has a Pair button, and it shows a code for you to type." },
  { at: "#delay-card", title: "Delay",
    description: "How much sound is held back before it plays. Raise it if you hear stutters, lower it if the speakers lag too far behind. It works while casting." },
  { at: "footer", title: "Start casting",
    description: "Press it to start and again to stop. The line below says what is happening, and the bar moves with the sound." },
  { at: "#header-tools", title: "Look and tour",
    description: "Pick light, dark or the Windows setting. Take the tour brings this back any time." },
];

let tour = null;

function startTour() {
  if ((tour && tour.isActive()) || $("speaker-dialog").open) return;
  // only what is on screen now: This PC mode hides the relay addresses
  const steps = TOUR_STEPS
    .filter((s) => !s.at || document.querySelector(s.at).getClientRects().length)
    .map((s) => ({ element: s.at, popover: { title: s.title, description: s.description } }));
  tour = window.driver.js.driver({
    steps: steps,
    popoverClass: "tour",
    showProgress: true,
    progressText: "{{current}} of {{total}}",
    prevBtnText: "Back",
    nextBtnText: "Next",
    doneBtnText: "Done",
    animate: !matchMedia("(prefers-reduced-motion: reduce)").matches,
    overlayColor: "#000",
    overlayOpacity: 0.62,
    overlayClickBehavior: "none",  // a stray click should not end it; the cross and Escape do
    disableActiveInteraction: true,  // no starting a cast from inside the tour
    stagePadding: 6,
    stageRadius: 14,
    // Driver.js only checks the window, and a card can sit in the part of main that is scrolled away
    onHighlightStarted: (element) => { if (element) element.scrollIntoView({ block: "center" }); },
    onDestroyed: () => api.save_settings({ tour_seen: true }),
  });
  tour.drive();
}
