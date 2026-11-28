"""Second opinion on flagged passages from a Claude vision model.

Cheap by design: the video pass keeps a short rolling buffer of small frames (FrameBuffer), turns the
seconds before each passage into ONE contact-sheet JPEG, and only passages the rules flagged are sent -
one image + a few lines of facts each. Every failure returns None, leaving the rule verdict unchanged.
"""

import base64
import json
import logging
from collections import deque

import cv2
import numpy as np

from backend.config import (
    AI_REVIEW_FRAME_WIDTH,
    AI_REVIEW_FRAMES,
    AI_REVIEW_MODEL,
    AI_REVIEW_SECONDS_BEFORE,
    ANTHROPIC_API_KEY,
)

logger = logging.getLogger(__name__)
BUFFER_STEP_SECONDS = 0.5


class FrameBuffer:
    """Last few seconds of small, box-annotated frames, one every BUFFER_STEP_SECONDS."""

    def __init__(self):
        self._frames = deque()
        self._last = -1e9

    def add(self, time_seconds, frame, draw):
        if time_seconds - self._last < BUFFER_STEP_SECONDS:
            return
        self._last = time_seconds
        small = frame.copy()
        draw(small)
        scale = AI_REVIEW_FRAME_WIDTH / small.shape[1]
        small = cv2.resize(small, (AI_REVIEW_FRAME_WIDTH, int(small.shape[0] * scale)))
        self._frames.append((time_seconds, small))
        while self._frames and time_seconds - self._frames[0][0] > AI_REVIEW_SECONDS_BEFORE + 1:
            self._frames.popleft()

    def snapshot(self):
        """The buffered frames, thinned to at most AI_REVIEW_FRAMES evenly spaced ones."""
        frames = list(self._frames)
        if len(frames) > AI_REVIEW_FRAMES:
            keep = np.linspace(0, len(frames) - 1, AI_REVIEW_FRAMES).round().astype(int)
            frames = [frames[i] for i in keep]
        return frames


def make_sheet(frames):
    """Contact sheet (3 columns), each tile labelled with its video time. None if there are no frames."""
    if not frames:
        return None
    tiles = []
    for time_seconds, tile in frames:
        tile = tile.copy()
        cv2.putText(tile, f"{time_seconds:.1f}s", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        tiles.append(tile)
    while len(tiles) % 3:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + 3]) for i in range(0, len(tiles), 3)]
    return np.vstack(rows)


PROMPT = """You review one possible tailgating event at an office turnstile (CCTV, one frame every ~1s, oldest first, \
time in the corner; green boxes carry track ids like #14).
Facts from the system: {facts}
Rule verdict: {reason}

Tailgating means someone passes through the turnstile without badging themselves, using another person's badge \
swipe (e.g. one person badges and a different person walks through, or someone reaches across to badge).
It is NOT tailgating when the person who badged is the person who walked through, or when people merely stand nearby.

Look at who is at the scanner badging and who walks through. Reply with JSON only:
{{"violation": true|false|null, "confidence": "high"|"medium"|"low", "reason": "<one short sentence>"}}
Use null if the images do not let you tell."""


def review(sheet_jpeg: bytes, passage: dict):
    """Returns {"violation": bool|None, "confidence": str, "reason": str} or None when unavailable/failed."""
    if not ANTHROPIC_API_KEY or not sheet_jpeg:
        return None
    try:
        import anthropic

        evidence = passage.get("evidence") or []
        facts = "; ".join(
            f"{e['log_type'].upper()} swipe ({e['employee']}) at {e['swipe_time']}s, nearest the scanner #{e['puncher']}, "
            f"crossed {e['crossers']}"
            for e in evidence
        ) or f"people crossed: {passage.get('track_ids')}, directions {passage.get('directions')}, swipes {passage.get('swipes')}"
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, timeout=30, max_retries=1)
        message = client.messages.create(
            model=AI_REVIEW_MODEL,
            max_tokens=200,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(sheet_jpeg).decode()}},
                    {"type": "text", "text": PROMPT.format(facts=facts, reason=passage.get("reason"))},
                ],
            }],
        )
        text = message.content[0].text
        result = json.loads(text[text.index("{"): text.rindex("}") + 1])
        return {"violation": result.get("violation"), "confidence": result.get("confidence"), "reason": str(result.get("reason", ""))}
    except Exception as exc:  # never fail a job over the second opinion
        logger.warning("AI review failed: %s", exc)
        return None
