"""Shared terminal formatting. Apply color after measuring plain columns."""
import os
import shutil
import sys
import textwrap


def color_enabled(stream=None):
    stream = sys.stdout if stream is None else stream
    return (stream.isatty() and not os.environ.get("NO_COLOR")
            and os.environ.get("TERM", "").lower() not in ("", "dumb"))


def style(text, code, *, stream=None):
    # Measure and wrap plain text first so ANSI escapes never affect alignment.
    return f"\033[{code}m{text}\033[0m" if color_enabled(stream) else text


def width():
    return max(24, min(72, shutil.get_terminal_size().columns - 1))


def field(label, value, *, warning=False, value_code=None):
    size = width()
    if size < 36:
        prefix = "  " + label + "  " if label else "    "
        indent = "    "
    else:
        prefix = f"  {label:<15}"
        indent = " " * len(prefix)
    text = textwrap.fill(value, width=size, initial_indent=prefix,
                         subsequent_indent=indent, break_on_hyphens=False)
    if warning:
        return style(text, "1;33")
    if value_code:
        text = prefix + style(text[len(prefix):], value_code)
    return text.replace(label, style(label, "36"), 1) if label else text


VIA = {"lxc": "36", "ssh": "35", "qga": "94"}


def notice(message, *, plain=False, target="", details=True):
    """Render one structured finding without styling the stored log."""
    title = (target + "  " if target else "") + message.title
    urgent = message.severity == "urgent"
    heading = textwrap.fill(("Urgent  " if urgent else "") + title, width=width(),
                            initial_indent="  ", subsequent_indent="    ")
    lines = [heading if plain else style(heading, "1;31" if urgent else "1;33")]
    for name in message.items if details else ():
        entry = textwrap.fill(name, width=width(), initial_indent="    - ",
                              subsequent_indent="      ", break_on_hyphens=False)
        lines.append(entry if plain else style(entry, "1"))
    return "\n".join(lines)
