"""Local illustration and music rendering. All artwork is generated from primitives."""

import io
import random
import re
import wave
from array import array
from math import exp, pi, sin
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageOps

PALETTE = ("#172833", "#33566b", "#8aa7a3", "#f6d697", "#db775c")


def colors(values):
    if not isinstance(values, list):
        values = []
    valid = [
        value
        for value in values
        if isinstance(value, str) and re.fullmatch("#[0-9a-fA-F]{6}", value)
    ]
    return [
        ImageColor.getrgb(value) for value in (valid + list(PALETTE[len(valid) :]))[:5]
    ]


def blend(a, b, mix):
    return tuple(round(x + (y - x) * mix) for x, y in zip(a, b))


def paint(path: Path, direction: dict, shape: str):
    rng = random.Random(str(direction.get("seed", path.stem)))
    width, height = {"方形": (900, 900), "横幅": (1120, 752), "竖幅": (752, 1120)}.get(
        shape, (900, 900)
    )
    background, middle, accent, light, warm = colors(direction.get("palette"))
    layout = direction.get("layout", "abstract")
    motifs = direction.get("motifs", [])
    if not isinstance(motifs, list):
        motifs = []
    art = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(art)
    for y in range(height):
        draw.line((0, y, width, y), fill=blend(background, middle, y / height))
    x, y = int(width * rng.uniform(0.37, 0.68)), int(height * rng.uniform(0.22, 0.37))
    radius = int(min(width, height) * 0.13)

    if layout == "landscape" or "mountains" in motifs or "sea" in motifs:
        draw.ellipse(
            (x - radius, y - radius, x + radius, y + radius),
            fill=warm if "sun" in motifs else light,
        )
        for index in range(4):
            ridge = int(height * (0.48 + 0.12 * index))
            points = [
                (left, ridge - rng.randint(0, height // 7))
                for left in range(-45, width + 65, 35)
            ]
            fill = blend(accent, background, index / 4)
            draw.polygon([*points, (width, height), (0, height)], fill=fill)
        for _ in range(160):
            level = rng.randint(int(height * 0.73), height)
            left = rng.randint(0, width)
            length = rng.randint(2, 75)
            tint = light if abs(left - x) < radius + level / 12 else middle
            draw.line(
                (left, level, left + length, level),
                fill=blend(background, tint, rng.uniform(0.25, 0.55)),
            )
    elif layout == "ink":
        art.paste(light, (0, 0, width, height))
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=warm)
        for index in range(14):
            left = rng.randint(0, width)
            foot = rng.randint(int(height * 0.85), height)
            tip = foot - rng.randint(height // 3, height // 2)
            bend = rng.randint(-width // 5, width // 5)
            tint = blend(background, light, index / 17)
            draw.line(
                (left, foot, left + bend // 2, (foot + tip) // 2, left + bend, tip),
                fill=tint,
                width=4,
            )
            for _ in range(9):
                at = rng.uniform(0.05, 0.85)
                stem_x, stem_y = left + bend * at, foot + (tip - foot) * at
                leaf_x = stem_x + rng.randint(-60, 60)
                draw.polygon(
                    ((stem_x, stem_y), (leaf_x, stem_y - 17), (leaf_x, stem_y - 30)),
                    fill=tint,
                )
    else:
        for index in range(10):
            left = rng.uniform(0.03, 0.87) * width
            top = rng.uniform(0.09, 0.83) * height
            span = rng.uniform(0.07, 0.31) * min(width, height)
            tile = (left, top, left + span, top + span)
            fill = (middle, accent, light, warm, background)[index % 5]
            if index % 3 == 0 or layout == "collage":
                draw.rectangle(tile, fill=fill)
            elif index % 3 == 1:
                draw.ellipse(tile, fill=fill)
            else:
                draw.polygon(
                    (
                        (left + span / 2, top),
                        (left + span, top + span),
                        (left, top + span),
                    ),
                    fill=fill,
                )
        for offset in range(10, radius * 2, 17):
            draw.arc(
                (x - offset, y - offset, x + offset, y + offset),
                210,
                355,
                fill=light,
                width=2,
            )

    if "city" in motifs:
        for left in range(0, width, 52):
            floor = height * rng.uniform(0.67, 0.86)
            draw.rectangle((left, floor, left + 43, height), fill=background)
            for yy in range(int(floor) + 13, height, 21):
                for xx in (left + 9, left + 26):
                    if rng.random() < 0.53:
                        draw.rectangle((xx, yy, xx + 5, yy + 9), fill=warm)
    if "window" in motifs:
        edge = width // 13
        draw.rectangle(
            (edge, edge, width - edge, height - edge), outline=accent, width=14
        )
        draw.line((width // 2, edge, width // 2, height - edge), fill=accent, width=8)
        draw.line((edge, height // 2, width - edge, height // 2), fill=accent, width=8)
    if "lantern" in motifs:
        for left in (width // 5, width * 4 // 5):
            draw.line((left, 0, left, height // 6), fill=background, width=3)
            draw.ellipse(
                (left - 22, height // 6, left + 22, height // 6 + 62),
                fill=warm,
                outline=light,
                width=4,
            )
    if "leaves" in motifs and layout != "ink":
        for _ in range(46):
            leaf_x, leaf_y = rng.randrange(width), rng.randrange(height // 2, height)
            draw.ellipse(
                (leaf_x, leaf_y, leaf_x + rng.randint(12, 38), leaf_y + 8), fill=accent
            )
    if "stars" in motifs or "rain" in motifs:
        for _ in range(125):
            left, top = rng.randrange(width), rng.randrange(height // 2)
            if "rain" in motifs:
                draw.line((left, top, left - 5, top + 17), fill=accent)
            elif (left - x) ** 2 + (top - y) ** 2 > radius**2:
                draw.ellipse((left, top, left + 2, top + 2), fill=light)
    if {"moon", "sun"}.intersection(
        m for m in motifs if isinstance(m, str)
    ) and layout in {"abstract", "collage"}:
        draw.ellipse(
            (x - radius, y - radius, x + radius, y + radius), outline=light, width=4
        )

    grain = ImageOps.colorize(
        Image.effect_noise(art.size, 45).filter(ImageFilter.GaussianBlur(0.22)),
        background,
        light,
    )
    Image.blend(art, grain, 0.13).save(path, format="PNG", optimize=True)


def save_image(path: Path, data: bytes):
    with Image.open(io.BytesIO(data)) as image:
        image.convert("RGB").save(path, format="PNG")


RATE = 22050
MOTIF = (
    (67, 1),
    (69, 0.5),
    (72, 0.5),
    (71, 1),
    (69, 1),
    (64, 1),
    (67, 1),
    (62, 1),
    (60, 2),
    (-1, 1),
    (64, 1),
    (67, 1),
    (72, 2),
    (71, 1),
    (67, 2),
)
TIMBRES = {
    "piano": (0.32, 0.12, 2.0),
    "bell": (0.12, 0.30, 1.3),
    "pluck": (0.42, 0.10, 4.2),
    "pad": (0.15, 0.07, 0.48),
}


def note_number(note, fallback):
    if isinstance(note, int) and -1 <= note <= 127:
        return note
    return fallback


def synthesize(path: Path, direction: dict, seconds: int):
    bpm = direction.get("bpm")
    if not isinstance(bpm, (int, float)) or not 35 <= bpm <= 260:
        bpm = 96
    beat = 60 / bpm
    track = array("f", [0]) * int(RATE * (seconds + 0.8))
    if not isinstance(direction.get("instrument"), str):
        direction = direction | {"instrument": "piano"}
    instrument = direction.get("instrument", "piano")
    harmonic, overtone, decay = TIMBRES.get(instrument, TIMBRES["piano"])
    attack = 0.09 if instrument == "pad" else 0.012

    def play(note, start, length, volume):
        if note < 0:
            return
        offset = int(start * RATE)
        pitch = 2 * pi * 440 * (2 ** ((note - 69) / 12)) / RATE
        end = min(len(track) - offset, int((length + 0.18) * RATE))
        for pos in range(end):
            elapsed = pos / RATE
            envelope = min(1, elapsed / attack, (end - pos) / (0.18 * RATE)) * exp(
                -elapsed * decay
            )
            phase = pitch * pos
            tone = sin(phase) + harmonic * sin(2 * phase) + overtone * sin(3.01 * phase)
            track[offset + pos] += volume * envelope * tone

    given = direction.get("melody")
    melody = []
    if isinstance(given, list):
        for pair in given[:128]:
            if (
                isinstance(pair, list)
                and len(pair) == 2
                and isinstance(pair[1], (int, float))
                and 0.125 <= pair[1] <= 8
            ):
                melody.append((note_number(pair[0], -1), pair[1]))
    melody = melody or MOTIF
    roots = direction.get("roots")
    roots = (
        [note_number(note, 48) for note in roots[:32]]
        if isinstance(roots, list)
        else []
    )
    roots = roots or [48, 45, 53, 55]
    third = 3 if direction.get("minor") is True else 4
    for bar, start in enumerate(range(0, int(seconds / beat), 4)):
        root = roots[bar % len(roots)]
        while root > 59:
            root -= 12
        while root < 36:
            root += 12
        for step, semitone in enumerate((0, 7, third, 12)):
            at = (start + step) * beat
            if at < seconds:
                play(root + semitone, at, beat * 1.5, 0.115 if not step else 0.075)

    start = 0.0
    while start < seconds:
        for note, length in melody:
            if start >= seconds:
                break
            play(note, start, min(length * beat * 0.92, seconds - start), 0.32)
            start += length * beat
    tail = int(0.55 * RATE)
    gain = 27000 / max(1, max(map(abs, track)))
    audio = array(
        "h",
        (
            int(value * gain * min(1, (len(track) - index) / tail))
            for index, value in enumerate(track)
        ),
    )
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(audio.tobytes())
