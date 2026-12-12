"""Original Streamlux help for the topics used by bundled Elgato profiles."""

ELGATO_TUTORIALS = "com.elgato.tutorial"
ELGATO_TUTORIAL_VERSION = "1.0.4.3"
TUTORIALS = {
    "actions": ("Actions",
                ("Select a key or dial, pick an action, and fill in its settings. Choose Save binding. "
                "Use Run action to try it from the editor.")),
    "folders": ("Folders",
                ("Select an empty key and choose Create folder on this key. Add controls inside the folder. "
                "Use Parent page to go back, or set a return delay under Folder settings.")),
    "pages": ("Pages",
              ("Use New page to extend the current profile. Assign Next page, Previous page, or Go to page to "
              "navigate from the deck itself. On a touch strip, you can also swipe to change pages.")),
    "profiles": ("Profiles",
                 ("Use the profile picker to change layouts. A Switch profile binding can target this deck or a "
                 "second connected deck. Each USB deck remembers its own profile, page, and brightness.")),
    "smart-profile": ("Application profiles",
                      ("Select a profile and open Settings → Application profiles. Choose an installed application "
                      "and enable automatic switching. The selected profile is your fallback for other apps.")),
    "multi-actions": ("Action sequences",
                      ("Assign Action sequence and choose Add steps. Arrange the actions in order. "
                      "Use a Wait step when an app or device needs extra time between actions.")),
    "dial-stacks": ("Dial stacks",
                    ("Select a dial and choose Create dial stack. Add a layer for each set of controls. "
                    "Press the dial to change layers, turn it to adjust the active layer, and tap the strip "
                    "to run the active layer’s tap action.")),
    "plugins": ("Plugins",
                ("Choose Install SDK plugin and select the plugin archive. For a compatible plugin, choose its "
                "action in the binding editor. Open plugin settings when the action has a property inspector.")),
    "accounts": ("Service accounts",
                 ("Open the settings for the action’s plugin to see how to connect its service. "
                 "For OBS Studio, enter the local WebSocket server details under Settings → OBS Studio.")),
    "volume-controller": ("Audio controls",
                          ("Assign Control audio device for a system input or output. For one application, start "
                          "playback in that app, then choose its stream under Control application audio.")),
    "wave-link": ("Application mixer",
                  ("Start playback in an application and open Application mixer in Streamlux to see its volume "
                  "and mute controls. Choose Exit mixer to return to the deck profile.")),
}
ELGATO_GUIDES = {
    "accounts": ("Elgato account preferences",
                 "https://help.elgato.com/hc/en-us/articles/360028236311-Elgato-Stream-Deck-Preferences"),
    "wave-link": ("Elgato Wave Link help", "https://help.elgato.com/hc/en-us/sections/360009124412-Wave-Link"),
}


def elgato_tutorial(action):
    family, _, topic = action.rpartition(".")
    return topic if family == ELGATO_TUTORIALS and topic in TUTORIALS else None
