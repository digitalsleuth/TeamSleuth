import re

from PyQt6.QtCore import Qt

from teamsleuth import zone
from teamsleuth.cachelinks import CacheLinks, tag_source
from teamsleuth.gui.pages import image_resource
from teamsleuth.render import esc
from teamsleuth.util import human_size

LINK_WIDTH = 360
THUMB_WIDTH = 160
STORE_WIDTH = 720
MAX_PER_RENDER = 300
REFERENCES_SHOWN = 10
NAME_RE = re.compile(r"cache://\d+")


def resource_name(row):
    return f"cache://{abs(hash(row['key']))}"


class ImageLinks:
    def __init__(self, case, reader):
        self.links = CacheLinks(case.cache_entries, case.messages)
        self.reader = reader
        self.images = {}

    def load(self, row):
        name = resource_name(row)
        if name not in self.images:
            try:
                image = image_resource(self.reader(row))
            except (OSError, ValueError):
                image = None
            if image is not None and image.width() > STORE_WIDTH:
                image = image.scaledToWidth(STORE_WIDTH, Qt.TransformationMode.SmoothTransformation)
            self.images[name] = image
        return name, self.images[name]

    def resolver(self, limit=MAX_PER_RENDER):
        used = [0]

        def resolve(tag):
            source = tag_source(tag)
            row = self.links.find(source) if source else None
            if row is None or used[0] >= limit:
                return None
            name, image = self.load(row)
            if image is None:
                return None
            used[0] += 1
            return f"<img src='{name}' width='{min(image.width(), LINK_WIDTH)}'>"

        return resolve

    def resources(self, html):
        return {name: self.images[name] for name in set(NAME_RE.findall(html)) if self.images.get(name) is not None}

    def candidates_html(self, message, colors):
        if not message.get("content") or not self.links.unlinked(message):
            return ""
        rows = []
        for delta, row in self.links.nearby(message):
            name, image = self.load(row)
            if image is None:
                continue
            rows.append(
                f"<tr><td><img src='{name}' width='{min(image.width(), THUMB_WIDTH)}'></td>"
                f"<td>{esc(row['key'])} — {esc(row['content_type'])}, {human_size(row['body_size'])}<br>"
                f"file written {esc(zone.convert(row['time']))} {zone.suffix()} ({delta:+.0f} s from this message)</td></tr>"
            )
        if not rows:
            return ""
        return (
            f"<h4 style='color:{colors['accent']}'>Possibly related cached images</h4>"
            f"<p style='color:{colors['dim']}'><i>Not proven. This message contains {self.links.unlinked(message)} image(s) whose cache entry was not found. "
            "These image files in the web cache have no surviving entry (so no URL) and were written close to the time of the message.</i></p>"
            f"<table cellspacing='6'>{''.join(rows)}</table>"
        )

    def referenced_by_html(self, row, colors):
        messages = self.links.referenced_by(row)
        if not messages:
            return ""
        items = "".join(
            f"<li>{esc(zone.convert(message['time']))} — {esc(message['from_name'])} in {esc(message.get('conversation_title') or message['conversation_id'])} (message {esc(message['id'])})</li>"
            for message in messages[:REFERENCES_SHOWN]
        )
        more = f"<li>… and {len(messages) - REFERENCES_SHOWN:,} more</li>" if len(messages) > REFERENCES_SHOWN else ""
        return f"<h4 style='color:{colors['accent']}'>Shown in {len(messages):,} message{'s' if len(messages) != 1 else ''}</h4><ul>{items}{more}</ul>"
