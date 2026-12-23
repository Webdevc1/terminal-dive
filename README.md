# Terminal Dive

Put `dive` in front of a download and Alcom swims through a cave in your terminal while it runs. The scene reacts to what the real command is doing.

![Six scenes: diving, quiet, a whale passing, finished, cave-in, diving](preview.png)

```
dive npm install
dive pip install numpy
dive git clone https://github.com/user/repo
dive                      # the demo: a fake install, nothing is downloaded
```

## Setup (Windows)

You need Python. There are no packages to install.

1. Double-click `setup.bat`. It adds this folder to your user PATH.
2. Open a **new** terminal and type `dive`.

Without setup, use the full path: `python C:\path\to\dive.py npm install`.

## What the scene means

| Scene | What the command is doing |
|---|---|
| Swimming | Printing output |
| Floating, eyes lighting the dark | No output for 3 seconds |
| Holding the wall while a whale passes | No output for 20 seconds |
| Red cave-in | It failed. The full error is printed afterwards |
| Huge open cavern | Finished |

Keys: **L** raw log, **Q** hide the scene (the command keeps running), **Ctrl+C** cancel.

## How it works

- The cave is made from random noise around a path that is carved first, so there is always a way through. `dive --seed 7` replays a cave in the demo.
- The cave is drawn with braille characters (8 dots per cell) and Alcom with quarter blocks (two colours per cell).
- The real command runs in the background and its output is read line by line. git reports a real percentage. npm and pip don't give an overall one, so you see a count instead and the depth is based on that.
- If the animation crashes, the command carries on and its output is printed normally.

## Limits

- The scene covers `npm install`, `pip install`/`download` and `git clone` over HTTPS. Other commands run normally, because they might ask a question the scene would hide.
- git can't ask for a login during a dive. Run the clone without `dive` for that.
- Tested mostly on Linux so far.

Built with help from Claude.
