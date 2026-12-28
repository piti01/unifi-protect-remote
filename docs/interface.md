# Interface guidelines

These rules are **mandatory** for every change to the web interface and to e-mail alerts, whether a person or an AI
writes it. A pull request that breaks one is not merged. `tests/test_interface.py` checks what a machine can check
(marked ✓); the rest is part of every review. To change a rule, change this file in the same pull request and say why.

## Layout

1. **One grid for all forms.** Every setting is one line: name and hint on the left, the control on the right. Build it
   with `field()` or `line()` in `settings.js`, inside a `.fields` box. No form gets a layout of its own.
2. **Controls line up.** They start at the same left edge, number fields have the same width, and switches sit at the
   right edge. Words before a field ("after", "at") have a fixed width, so that they do not shift it.
3. **Units stand behind the field**, never in the name: "Keep recordings [30] days", not "Keep recordings, days". ✓
4. **Group by tabs, do not stack.** The settings of a console are tabs made with `segments()`, centered
   above their content: an icon and one word each, on every screen, with the full name above the content. A new setting
   goes into the tab it belongs to. Do not add folding sections; only consoles and cameras, which are lists, fold.
5. **Reuse what is there:** `.card`, `.fields`, `.segments`, `.pills`, `.note`, `.actions`, `onOff()`. Write new CSS
   only if none of them fits.
6. **Colors come from the variables** at the top of `style.css`, so that light and dark both work. No colors and no
   inline styles in JavaScript, except measured values such as a position on the timeline. ✓
7. **It works on a phone.** At 375 pixels nothing scrolls sideways, and controls move below their names.
8. **Ask before deleting recordings**, with `ask()`: how many, how large, and that it cannot be undone. Cancel comes first,
   apart from the others, and has the focus. Short words with an icon, deleting in red. Never delete recordings as a side effect of another setting; offer to keep them.
9. **Show that work goes on.** Whatever can take longer than a second shows `progress()`, with real numbers if there are any.

## Words

10. **Names say what the user gets**, not how it works inside: "Download speed", not "Load on the console"; "Address and
    login", not "Connection". Someone who sees the name alone must know what is behind it.
11. **Explain in one short sentence** what is not obvious, as a hint or at the top of a tab: what happens, and when to
    choose another value.
12. **English and German**, as described in [AGENTS.md](../AGENTS.md). ✓

## Alerts

13. **Every alert can be switched off for each console**, and is on by default, also for existing configurations. ✓
14. **Every limit can be set**, next to the switch, with a sensible default. Switching off keeps the limit.
15. **Switching off stops the e-mail only.** The status keeps showing the problem.
16. **The status and the e-mail use the same limit.** Never put a second, fixed limit into the interface.
17. **One cause, one e-mail**, a reminder once a day, and an all-clear only when it is really resolved. A value that
    moves around its limit must not send an e-mail each time.
18. **Consoles are independent.** Storage, its limits and its alerts are checked and shown for each console, because they
    may belong to different people. A problem of one never delays or hides anything of another.

## Before you are done

- Look at the change in a browser, on a wide window and at 375 pixels, light and dark, in English and German.
  `tests/fake_protect.py` provides a console.
- Open the setup assistant as well: it uses the same forms.
- Save, reload, and check that the value is still there.
- Render the animation in the README again if it shows what you changed, see [animation.md](animation.md).
