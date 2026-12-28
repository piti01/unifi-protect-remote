# The animation in the README

[animation.webp](animation.webp) shows visitors in less than half a minute what the interface looks like and how it is
used. It is recorded from the real interface by a script and never drawn, edited or captured by hand, so that anyone can
make it again and it never promises something that does not exist.

```bash
.venv/bin/python docs/animation.py     # takes about half a minute
```

The script needs Chrome, Chromium, Edge or Brave, which runs invisibly with an empty profile. If it is not found, set
`BROWSER` to its program file. Nothing else has to be installed.

## When to render it again

**Whenever something that the animation shows looks or works differently**, in the same commit as the change: layout,
colors, icons, English texts, navigation, or a step of the story. Not needed for changes that nobody can see, or that
concern only other pages, the German texts, dark mode or phones. When in doubt, render it.

If a step no longer works, the script stops and says what it was waiting for. Then adapt `story()`, never the interface.

## What it shows

1. The recordings of a console on the timeline
2. Dragging over the timeline to choose a period
3. Watching a recording
4. Switching to another console
5. The status, with the storage by camera and by event
6. The settings of a console

A new feature gets a place only if a first-time visitor should know it. Then shorten or replace something else.

## Rules

1. **Only made-up data.** Everything comes from `tests/fake_protect.py`. No real names, pictures, addresses, folders or
   disk sizes, not even those of the computer that renders it.
2. **The real interface.** The script may add only the mouse pointer and the line of text at the bottom. It does not hide or
   restyle anything.
3. **One idea per step.** Announce it in the line at the bottom, in plain English and at most 65 characters, then do it, then
   hold still for 1.5 to 2 seconds so that people can read.
4. **Calm.** One pointer movement at a time, no zooming, no effects, no flashing.
5. **Short and small.** At most 30 seconds and 3 MB, which the script enforces. Store only the part of the picture that
   changes.
6. **Light mode, English, 1200 × 780 pixels**, always the same, so that it stays readable at the width of the README.
7. **Describe it.** The image in the README has an alternative text that says what is shown. Keep it in step with the story.

## Before you commit it

Open `docs/animation.webp` in a browser and watch it once completely: every step is there, the pointer hits what it
clicks, no error message, no half-loaded page, and the end leads back to the beginning without confusion.
