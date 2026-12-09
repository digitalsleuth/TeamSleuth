"""Reads Microsoft Whiteboard boards, from .whiteboard files and from boards a browser cached: the items on each board and the edits stored with it."""

from __future__ import annotations

import base64
import copy
import json
import re
import struct
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from teamsleuth import discover, fluid, log, profiles, reading
from teamsleuth.aliases import Row, Rows
from teamsleuth.util import fmt_ts, ts_key

if TYPE_CHECKING:
    from teamsleuth.idb import IdbDump, IdbRecord

INFO_KEY = "Whiteboards"
NOT_COLLECTED = "Not collected. This case was saved before whiteboards were read, and the Whiteboards table is empty for that reason. Parse the source folders again to list them."
NOT_FOUND = "No whiteboard file or cached whiteboard was found, so the Whiteboards table is empty."
READ_NOTE = "Read {files:,} whiteboard file(s) and {cached:,} cached whiteboard(s): {items:,} item(s) and {edits:,} stored edit(s)."
FILE_MAGIC = bytes.fromhex("578f1cd0d067344b9ffb4f5a48069ec5")
GZIP_START = b"\x1f\x8b\x08"
GZIP_WINDOW = 31
MESSAGE_START = '{"clientId"'
TREE_TYPE = "SharedTree"
EDIT_MESSAGE = "op"
JOIN_MESSAGE = "join"
LAST_EDITOR_KEY = '"key":"lastEdit'
ROOT_ID = 0
BEFORE, AFTER = 0, 1
INSERT, DETACH, BUILD, SET_VALUE, CONSTRAINT, COMPRESSED_BUILD = range(6)
NO_VALUE = object()
ROW_BOARD, ROW_ITEM, ROW_EDIT, ROW_LATER = "Board", "Item on the board", "Stored edit", "Later edit (not applied)"
ITEMS = "4c817bcf-4947-42fe-9596-5f997a251e28"
CONTENT = "3e029a25-a671-459d-a63b-61ff015f3a5a"
POSITION = "b4357ff6-6b4d-45cc-a7c2-7a8713bdbbc7"
SIZE = "9386d8ff-a07f-43c7-8e8e-27eea894475c"
ROTATION = "f9bdf754-ccb4-4619-bd7b-e35d79795029"
X, Y = "2f1e094b-d5ef-4074-ac29-a8f0b1bc3ecb", "2f1e094b-d5ef-4074-ac29-a8f0b1bc3ecc"
WIDTH, HEIGHT = "5a75ce50-1863-4a64-b789-38aa8185be9f", "4e58df90-cada-42f2-b992-b884819d7098"
PARAGRAPH = "71afc052-c37e-47b4-8ff9-e1c13f891d3f"
RUN_TEXT = "2f303ef3-d5ae-4915-814f-0f0bbc007030"
TEXT_TRAITS = frozenset({"4da7aac5-0215-42c5-b2ba-903d1d0231be", "f4359d97-7ed2-4ee3-b765-a098aead4dca", "06fcc619-74f6-4b8c-97b7-f4f2b1b74351"})
STAMP = "373cc70b-39c2-47b0-b61e-ab8ee9e40c8a"
STAMP_TIME = "2d6c7e8e-b88e-43b0-a6df-29fd589dafc6"
USER_ID = "755e0c8f-9249-4322-a583-697c107ee82d"
NAMED_COLOUR, COLOUR_NAME, COLOUR_VALUE = "64a806c0-faa3-4742-bab9-32e27c978ce1", "b037a375-ce69-4437-a55d-2894f4d4319b", "cec0632b-7f25-42b0-b4a3-219b959fde74"
FILL = "1a05d5b6-7a48-414a-ab36-fdc547deedac"
RGBA = "5e7ade52-ce98-4e6b-8a61-fc7aa43ba8c8"
CHANNELS = ("c80c5c72-a0a0-48ce-8e60-9f867c33c6f4", "cca73c80-a8c3-46af-afc3-ecd9de1f206a", "3a1e25f9-d03e-4cdc-b788-4abf5923a7a8", "dc5c1881-0875-41b5-bc93-5299b401bade")
COLOUR_TRAITS = frozenset({"4370f575-e317-4078-9fbe-7a776ee71e00", "7939db4c-c01b-4296-bd5b-2ef1d8e91111", FILL})
KINDS = {
    "02f0256e-2bd7-4132-b538-8d49d1977e9a": "Sticky note",
    "32493696-d14d-463e-b952-ac4a272d8796": "Text",
    "cd6ed5e7-0f9d-4b94-a923-a0739c79cd23": "Shape",
    "136d75e1-268d-46bb-8953-6065907d4a63": "Ink",
    "ef8790e4-8e52-49bd-ab73-65b840f8ba76": "Picture",
    "c9811091-b727-43c8-828b-85ed49c808d3": "Emoji",
}
OTHER_KIND = "Other item"
CENTRED_KINDS = frozenset({"Shape", "Picture", "Emoji"})
EMOJI = {"c9811091-b727-43c8-828b-85ed49c808d3": "❤️"}
EMOJI_SIZE = 56.0
INK_STROKE = "5e6694f7-7269-430c-a714-5230e59ee5e9"
INK_STROKE_PLACE = "2bfb0045-5cfe-45b8-b78a-1cebcc0e9942"
INK_BRUSH = "52fe991e-8d68-4deb-95ff-d941d8e71bc1"
INK_COLOUR = "bc87b0fb-ea75-4ee2-80d6-a0e1f9b7dded"
INK_CHANNELS = ("0033d87c-9fef-4834-b670-9e8ce93d15fb", "57bf2883-0707-45fd-9e4a-b42375e52504", "f00a50ec-9987-43bb-82b7-4e7d7870087a")
INK_ALPHA = "75580d8b-cd96-4b84-afc4-705a9978e53b"
INK_POINTS = "81d2b267-2cb4-463a-9e4c-8f93942f9252"
INK_DATA = "1afc45c2-ec52-4245-8a13-aab35de7fc27"
INK_DATA_PLACE = "2a7e8476-35c3-4d4e-b61c-9e05974d5d66"
INK_SCALE = "7cca656a-ad10-4d47-8dc3-976e24672c7e"
INK_POINT = struct.Struct(">iiif")
INK_WIDTH = 4.0
INK_UNORDERED = "channels {values} (order not known)"
PICTURE_SIZE = "91477f5a-d607-4b57-8abf-d902ade12268"
PICTURE_BLOB = "eab9da81-5741-4b8c-9088-452ea62b8e00"
OTHER_COPY = " (copy {number}, sequence {sequence})"
NO_TEXT = "{kind} (no text)"
CHANGES = {POSITION: "Moved", SIZE: "Resized", ROTATION: "Rotated", STAMP: "Edit stamp", **dict.fromkeys(TEXT_TRAITS, "Text"), **dict.fromkeys(COLOUR_TRAITS, "Colour")}
OTHER_CHANGE = "Other change"
ALIGN = "4b3f84e2-9dca-46f8-820a-f811a2192764"
FONT_SIZE = "6e40c8ee-dd0d-4cca-aa15-300655878bd5"
FONT_FAMILY = "13718c73-1bee-459d-8d34-05f938e63161"
FONT_WEIGHT = "67463a91-f689-4d12-8be7-97c73b0ac2ef"
STROKE = "d905d3cd-3421-4460-a8a7-97928df1ac4e"
STROKE_WIDTH = "44f873c3-a146-4fac-873a-d2357296e33c"
SHAPE_TYPE = "ebbf1545-ba08-48e6-ae20-3962cb0537c3"
SHAPE_TYPES = {"208c7c2e-733d-4f47-af22-ced77889fc46": "rectangle"}
TEXT_COLOUR = "7939db4c-c01b-4296-bd5b-2ef1d8e91111"
COLOUR_NUMBERS = re.compile(r"[\d.]+")
HEX_COLOUR = re.compile(r"#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")
OPAQUE = 255
PARTS = {POSITION: "place", SIZE: "size", ROTATION: "rotation", **dict.fromkeys(TEXT_TRAITS, "text"), **dict.fromkeys(COLOUR_TRAITS, "colour")}
STEP_START = "Before the first stored edit (sequence {sequence})"
STEP_EDIT = "Sequence {sequence}, {time}, by {by}: {what}"
STEP_STORED = " (the board as stored)"
STEP_AS_STORED = "The board as stored (sequence {sequence})"
STEP_LATER = " (later edit, not in the stored board)"
REMOVED_UNKNOWN = "{count:,} item(s) removed after this point are not drawn: what they held is not stored."
ADDED, REMOVED = "Item added", "Item removed"
COLOUR_PREFIX, COLOUR_SUFFIX = "Colors.", ".Text"
NUMBER_PLACES = 2
SHORT_CLIENT = 8
NOT_IN_SNAPSHOT = "Not in the board shown: this edit came after the stored board was made, and it is not applied."
UNKNOWN_CLIENT = "client {client}… (not named in the stored join messages)"
UNREAD_MESSAGES = "{count:,} stored message(s) could not be read as edits (for example compressed ones) and are not listed."
HISTORY_UNREAD = "The board's edit history is stored in separate parts that were not read; only the stored board is shown."
UNREADABLE = "This whiteboard could not be read ({error})."
BOARD_NOTE = "Created {created}. {items:,} item(s) on the stored board (sequence {sequence}); {edits:,} stored edit(s), {later:,} of them after the board shown."


class Unreadable(ValueError):
    pass


@dataclass
class Node:
    definition: str
    ident: Any = None
    payload: Any = NO_VALUE
    traits: dict[str, list[Node]] = field(default_factory=dict)


@dataclass
class Tree:
    root: Node
    nodes: dict[Any, Node] = field(default_factory=dict)
    parents: dict[int, tuple[Node, str]] = field(default_factory=dict)
    detached: dict[Any, list[Node]] = field(default_factory=dict)
    items_of: dict[Any, Node] = field(default_factory=dict)

    def parent_of(self, node: Node) -> tuple[Node, str] | None:
        """Give the node that holds a node, with the trait it is in."""
        return self.parents.get(id(node))


@dataclass
class Change:
    sequence: int
    time: Any
    by: str
    parent: Any
    label: str
    nodes: list[Node] = field(default_factory=list)
    detach: bool = False
    removed: list[Any] = field(default_factory=list)


@dataclass
class Drawn:
    kind: str
    ident: Any
    x: float
    y: float
    width: float | None
    height: float | None
    rotation: float = 0.0
    text: str = ""
    shape: str = ""
    colour: str = ""
    fill: tuple[int, int, int, int] | None = None
    stroke: tuple[int, int, int, int] | None = None
    stroke_width: float = 0.0
    text_colour: tuple[int, int, int, int] | None = None
    font_size: float | None = None
    font_family: str = ""
    font_weight: str = ""
    align: str = ""
    unknown: frozenset[str] = frozenset()
    touched: bool = False
    strokes: list[list[tuple[float, float]]] = field(default_factory=list)
    picture: str = ""


@dataclass
class BoardState:
    sequence: int | None
    label: str
    items: list[Drawn]
    notes: list[str] = field(default_factory=list)


@dataclass
class Board:
    strings: list[str]
    history: list[Any]
    sequence: int | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    users: dict[str, dict[str, Any]] = field(default_factory=dict)
    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    created: Any = None
    last_edit: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    redirects: dict[str, str] = field(default_factory=dict)


def _name(value: Any, strings: Sequence[str]) -> str:
    """Give an interned name by its number, or the name itself."""
    if isinstance(value, int) and not isinstance(value, bool):
        if not 0 <= value < len(strings):
            raise Unreadable(f"a name number {value} that is not stored")
        return strings[value]
    return str(value)


def _is_id(value: Any) -> bool:
    """Tell whether a value is a node ID."""
    return isinstance(value, int) and not isinstance(value, bool)


def compressed_node(raw: Any, strings: Sequence[str], last: list[Any] | None = None) -> Node:
    """Decode a node written in the compressed form: definition, optional ID (one past the last ID when left out), optional payload, then its traits."""
    if not isinstance(raw, list) or not raw:
        raise Unreadable("a node that is not a list")
    last = [None] if last is None else last
    node = Node(_name(raw[0], strings))
    rest = raw[1:]
    if rest and _is_id(rest[0]):
        node.ident, rest = rest[0], rest[1:]
    elif last[0] is not None:
        node.ident = last[0] + 1
    last[0] = node.ident
    if len(rest) == 2 or (len(rest) == 1 and isinstance(rest[0], list) and len(rest[0]) == 1):
        node.payload, rest = rest[0][0], rest[1:]
    if len(rest) > 1 or (rest and (not isinstance(rest[0], list) or len(rest[0]) % 2)):
        raise Unreadable("a node whose traits cannot be read")
    pairs = rest[0] if rest else []
    for number in range(0, len(pairs), 2):
        node.traits[_name(pairs[number], strings)] = [compressed_node(child, strings, last) for child in pairs[number + 1]]
    return node


def plain_node(raw: Mapping[str, Any]) -> Node:
    """Decode a node written out in full."""
    traits = {str(label): [plain_node(child) for child in children] for label, children in (raw.get("traits") or {}).items()}
    return Node(str(raw.get("definition", "")), raw.get("identifier"), raw.get("payload", NO_VALUE), traits)


def walk(node: Node) -> Iterator[Node]:
    """Give a node and every node under it, in order."""
    yield node
    for children in node.traits.values():
        for child in children:
            yield from walk(child)


def _index(tree: Tree, node: Node, parent: Node | None = None, label: str = "") -> None:
    """Record a node and those under it in the tree's ID and parent lists."""
    if node.ident is not None:
        tree.nodes[node.ident] = node
    if parent is not None:
        tree.parents[id(node)] = (parent, label)
    for trait, children in node.traits.items():
        for child in children:
            _index(tree, child, node, trait)


def _trait_of(tree: Tree, place: Mapping[str, Any]) -> tuple[list[Node], int]:
    """Give the trait a place is in and the index it stands for."""
    if "referenceTrait" in place:
        trait = place["referenceTrait"]
        parent = tree.nodes.get(trait.get("parent"))
        if parent is None:
            raise Unreadable(f"a place under node {trait.get('parent')}, which is not on the board")
        children = parent.traits.setdefault(str(trait.get("label")), [])
        return children, 0 if place.get("side") == AFTER else len(children)
    sibling = place.get("referenceSibling")
    held = tree.parent_of(tree.nodes[sibling]) if sibling in tree.nodes else None
    if held is None:
        raise Unreadable(f"a place beside node {sibling}, which is not on the board")
    parent, label = held
    children = parent.traits[label]
    position = next((number for number, child in enumerate(children) if child.ident == sibling), None)
    if position is None:
        raise Unreadable(f"node {sibling}, which is no longer where it was")
    return children, position + (1 if place.get("side") == AFTER else 0)


def _forget(tree: Tree, nodes: Iterable[Node]) -> None:
    """Take nodes off the tree's parent list once they are detached."""
    for node in nodes:
        for each in walk(node):
            tree.parents.pop(id(each), None)
            if tree.nodes.get(each.ident) is each:
                del tree.nodes[each.ident]


def built_nodes(change: Mapping[str, Any], strings: Sequence[str]) -> list[Node]:
    """Decode the nodes a build change makes."""
    if change.get("type") == COMPRESSED_BUILD:
        last: list[Any] = [None]
        return [compressed_node(item, strings, last) for item in change.get("source") or []]
    return [plain_node(item) for item in change.get("source") or []]


def apply(tree: Tree, change: Mapping[str, Any], strings: Sequence[str]) -> None:
    """Apply one change of an edit to a tree."""
    kind = change.get("type")
    if kind in (BUILD, COMPRESSED_BUILD):
        tree.detached[change.get("destination")] = built_nodes(change, strings)
    elif kind == INSERT:
        nodes = tree.detached.pop(change.get("source"), None)
        if nodes is None:
            raise Unreadable(f"an insert of built nodes {change.get('source')} that were not built")
        children, position = _trait_of(tree, change.get("destination") or {})
        children[position:position] = nodes
        owner, label = _owner(tree, children)
        for node in nodes:
            _index(tree, node, owner, label)
        for each in (each for node in nodes for each in walk(node) if each.ident is not None):
            if (item := _item_above(tree, each.ident)) is not None:
                tree.items_of[each.ident] = item
    elif kind == DETACH:
        source = change.get("source") or {}
        children, start = _trait_of(tree, source.get("start") or {})
        same, end = _trait_of(tree, source.get("end") or {})
        if same is not children:
            raise Unreadable("a detach that spans two places")
        removed = children[start:end]
        del children[start:end]
        _forget(tree, removed)
        if change.get("destination") is not None:
            tree.detached[change.get("destination")] = removed
    elif kind == SET_VALUE:
        target = tree.nodes.get(change.get("nodeToModify"))
        if target is None:
            raise Unreadable(f"a value set on node {change.get('nodeToModify')}, which is not on the board")
        target.payload = change.get("payload") if change.get("payload") is not None else NO_VALUE
    elif kind != CONSTRAINT:
        raise Unreadable(f"a change of a kind that is not read, type {kind}")


def _owner(tree: Tree, children: list[Node]) -> tuple[Node | None, str]:
    """Give the node and trait that hold a list of children."""
    for node in walk(tree.root):
        for label, held in node.traits.items():
            if held is children:
                return node, label
    return None, ""


def stored_tree(board: Board) -> Tree:
    """Build the stored board by replaying its edit history."""
    tree = Tree(Node("", ROOT_ID))
    tree.nodes[ROOT_ID] = tree.root
    for chunk in board.history:
        if "chunk" not in chunk:
            board.note = HISTORY_UNREAD
            continue
        for edit in chunk["chunk"]:
            for change in edit.get("changes") or []:
                apply(tree, change, board.strings)
    return tree


def _parsed(value: Any) -> Any:
    """Read stored JSON from bytes or text; None when it is not JSON."""
    try:
        return json.loads(value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else value)
    except (ValueError, UnicodeDecodeError, TypeError):
        return None


def messages_in(text: str) -> Iterator[dict[str, Any]]:
    """Give the stored messages in a run of text that holds them one after another."""
    decoder = json.JSONDecoder()
    for found in re.finditer(re.escape(MESSAGE_START), text):
        try:
            value, _ = decoder.raw_decode(text, found.start())
        except ValueError:
            continue
        if isinstance(value, dict) and "sequenceNumber" in value:
            yield value


def _user(value: Any) -> dict[str, Any]:
    """Give the user of a client's details, or an empty one."""
    found = (value or {}).get("user") if isinstance(value, dict) else None
    return found if isinstance(found, dict) else {}


def board_from(blobs: Iterable[Any], messages: Iterable[Any]) -> list[Board]:
    """Gather the boards of a Fluid document from its stored files and messages."""
    boards: list[Board] = []
    users: dict[str, dict[str, Any]] = {}
    clients: dict[str, dict[str, Any]] = {}
    found: dict[Any, dict[str, Any]] = {}
    extra: dict[str, Any] = {}
    redirects: dict[str, str] = {}
    for blob in blobs:
        text = blob.decode("utf-8", errors="replace") if isinstance(blob, (bytes, bytearray)) else str(blob)
        value = _parsed(text)
        if isinstance(value, dict) and "editHistory" in value and "internedStrings" in value:
            boards.append(Board(list(value.get("internedStrings") or []), list((value.get("editHistory") or {}).get("editChunks") or [])))
        elif isinstance(value, dict) and set(value) == {"minimumSequenceNumber", "sequenceNumber"}:
            extra["sequence"] = value["sequenceNumber"]
        elif isinstance(value, dict) and "createContainerTimestamp" in value:
            extra["created"] = value["createContainerTimestamp"]
            if isinstance(value.get("message"), dict):
                extra["summarized"] = value["message"].get("sequenceNumber")
        elif isinstance(value, dict) and isinstance(value.get("lastEditDetailsKey"), dict):
            extra["last_edit"] = value["lastEditDetailsKey"]
        elif isinstance(value, list) and value and all(isinstance(item, list) and len(item) == 2 and isinstance(item[1], dict) and "client" in item[1] for item in value):
            for client, details in value:
                clients[str(client)] = _user(details["client"])
        elif isinstance(value, list) and value and all(isinstance(item, list) and len(item) == 2 and all(isinstance(part, str) for part in item) for item in value):
            redirects.update(value)
        elif value is None and MESSAGE_START in text:
            for message in messages_in(text):
                found[message["sequenceNumber"]] = message
    for message in messages:
        if isinstance(message, dict) and "sequenceNumber" in message:
            found[message["sequenceNumber"]] = message
    for message in found.values():
        if message.get("type") == JOIN_MESSAGE:
            joined = _parsed(message.get("data")) if isinstance(message.get("data"), str) else message.get("data")
            if isinstance(joined, dict) and joined.get("clientId"):
                clients[str(joined["clientId"])] = _user(joined.get("detail"))
    for user in [*clients.values(), _user(extra.get("last_edit"))]:
        if user.get("oid"):
            users[str(user["oid"])] = user
    for board in boards:
        board.sequence = extra.get("sequence", extra.get("summarized"))
        board.created = extra.get("created")
        board.last_edit = extra.get("last_edit") or {}
        board.users, board.clients, board.redirects = users, clients, redirects
        board.messages = [found[number] for number in sorted(found)]
    return boards


def file_parts(data: bytes) -> list[bytes]:
    """Give the stored parts of a .whiteboard file, each of which is compressed on its own."""
    if not data.startswith(FILE_MAGIC):
        raise Unreadable("it does not start as a whiteboard file does")
    blobs: list[bytes] = []
    position = data.find(GZIP_START)
    while position >= 0:
        stream = zlib.decompressobj(GZIP_WINDOW)
        try:
            blobs.append(stream.decompress(data[position:]))
            position = data.find(GZIP_START, len(data) - len(stream.unused_data))
        except zlib.error:
            position = data.find(GZIP_START, position + 1)
    return blobs


def person(user: Mapping[str, Any]) -> str:
    """Name a user with the address they signed in with."""
    name, address = str(user.get("name") or ""), str(user.get("email") or user.get("id") or "")
    return f"{name} ({address})" if name and address and address not in name else name or address


def _number(value: Any) -> str:
    """Write a stored number briefly."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return ""
    return f"{value:.{NUMBER_PLACES}f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def _value(node: Node | None, label: str) -> Any:
    """Give the payload of a node's first child in a trait."""
    children = node.traits.get(label) if node else None
    return children[0].payload if children and children[0].payload is not NO_VALUE else None


def _child(node: Node | None, label: str) -> Node | None:
    """Give a node's first child in a trait."""
    children = node.traits.get(label) if node else None
    return children[0] if children else None


def text_of(nodes: Iterable[Node]) -> str:
    """Give the text held under nodes, one paragraph to a line."""
    lines = ("".join(str(run.payload) for run in each.traits.get(RUN_TEXT, []) if isinstance(run.payload, str)) for node in nodes for each in walk(node) if each.definition == PARAGRAPH)
    return "\n".join(line for line in lines if line)


def colour_of(content: Node | None) -> str:
    """Describe the colour of an item."""
    for label in COLOUR_TRAITS:
        colour = _child(content, label)
        if colour is None:
            continue
        if colour.definition == NAMED_COLOUR:
            name = str(_value(colour, COLOUR_NAME) or "").removeprefix(COLOUR_PREFIX).removesuffix(COLOUR_SUFFIX)
            stored = str(_value(colour, COLOUR_VALUE) or "")
            return f"{name} ({stored})" if name and stored else name or stored
        rgba = next((each for each in walk(colour) if each.definition == RGBA), None)
        if rgba is not None:
            return f"rgba({', '.join(_number(_value(rgba, channel)) for channel in CHANNELS)})"
    return ""


def _stamp(node: Node | None, board: Board) -> tuple[Any, str]:
    """Give the time and person an item's edit stamp names."""
    if node is None:
        return None, ""
    oid = next((each.payload for each in walk(node) if _is_named(node, each, USER_ID)), None)
    when = next((each.payload for each in walk(node) if _is_named(node, each, STAMP_TIME)), None)
    return when, person(board.users.get(str(oid), {})) or (str(oid) if oid else "")


def _is_named(top: Node, node: Node, label: str) -> bool:
    """Tell whether a node sits in a trait of that name somewhere under the top node."""
    return any(node is child for each in walk(top) for child in each.traits.get(label, []))


def ink_strokes(content: Node | None) -> list[list[tuple[float, float]]]:
    """Give the points of each stroke of an ink item, from the item's own corner."""
    found: list[list[tuple[float, float]]] = []
    for stroke in content.traits.get(INK_STROKE, []) if content else []:
        points = _child(stroke, INK_POINTS)
        data, scale = _value(points, INK_DATA), _float(_value(points, INK_SCALE))
        try:
            raw = base64.b64decode(data["base64"], validate=True)
        except (KeyError, TypeError, ValueError):
            continue
        if scale is None or len(raw) % INK_POINT.size:
            continue
        places = (_child(stroke, INK_STROKE_PLACE), _child(points, INK_DATA_PLACE))
        left, top = (sum(_float(_value(place, axis)) or 0.0 for place in places) for axis in (X, Y))
        found.append([(x * scale + left, y * scale + top) for x, y, _, _ in INK_POINT.iter_unpack(raw)])
    return found


def ink_colour(content: Node | None) -> tuple[tuple[int, int, int, int] | None, str]:
    """Give the colour of an ink item and how to describe it; no colour when the order of its channels would matter."""
    colour = _child(_child(_child(content, INK_STROKE), INK_BRUSH), INK_COLOUR)
    values = [_float(_value(colour, channel)) for channel in INK_CHANNELS]
    if any(value is None for value in values):
        return None, ""
    if len(set(values)) > 1:
        return None, INK_UNORDERED.format(values=", ".join(_number(value) for value in values))
    opacity = _float(_value(colour, INK_ALPHA))
    grey, alpha = round(values[0] or 0), round(OPAQUE * (1.0 if opacity is None else opacity))
    return (grey, grey, grey, alpha), f"rgba({grey}, {grey}, {grey}, {alpha})"


def item_fields(item: Node, board: Board) -> Row:
    """Read what an item on the board shows: kind, text, colour, place and size."""
    content = _child(item, CONTENT)
    position, size = _child(item, POSITION), _child(content, PICTURE_SIZE) or _child(item, SIZE)
    when, by = _stamp(_child(content, STAMP), board)
    kind = KINDS.get(content.definition, OTHER_KIND) if content else OTHER_KIND
    return {
        "kind": kind,
        "text": EMOJI.get(content.definition) or text_of([content]) if content else "",
        "colour": ink_colour(content)[1] or colour_of(content),
        "x": _number(_value(position, X)),
        "y": _number(_value(position, Y)),
        "width": _number(_value(size, WIDTH)),
        "height": _number(_value(size, HEIGHT)),
        "rotation": _number(_value(item, ROTATION)),
        "node": "" if item.ident is None else item.ident,
        "stamp": when,
        "by": by,
    }


def items(tree: Tree) -> list[Node]:
    """Give the items on the board, in their stored order."""
    return [child for node in walk(tree.root) for label, children in node.traits.items() if label == ITEMS for child in children]


def _item_above(tree: Tree, ident: Any) -> Node | None:
    """Give the item a node belongs to, the node itself if it is one, also for a node since removed."""
    node = tree.nodes.get(ident)
    while node is not None and (held := tree.parent_of(node)) is not None:
        if held[1] == ITEMS:
            return node
        node = held[0]
    return tree.items_of.get(ident)


def item_label(item: Node | None) -> str:
    """Name an item by its text, or by its kind when it has none."""
    if item is None:
        return ""
    content = _child(item, CONTENT)
    return text_of([item]) or NO_TEXT.format(kind=KINDS.get(content.definition, OTHER_KIND) if content else OTHER_KIND)


def edit_of(contents: Any) -> dict[str, Any] | None:
    """Find the edit inside the layers of a stored message's contents."""
    value = _parsed(contents) if isinstance(contents, str) else contents
    for _ in range(8):
        if not isinstance(value, dict):
            return None
        if isinstance(value.get("edit"), dict):
            return value["edit"]
        value = value.get("contents", value.get("content"))
        value = _parsed(value) if isinstance(value, str) else value
    return None


def _target(change: Mapping[str, Any], tree: Tree) -> tuple[Any, str]:
    """Give the node and trait a change works on."""
    place = change.get("destination") if change.get("type") == INSERT else (change.get("source") or {}).get("start") if change.get("type") == DETACH else None
    if isinstance(place, dict) and "referenceTrait" in place:
        return place["referenceTrait"].get("parent"), str(place["referenceTrait"].get("label"))
    sibling = tree.nodes.get(place.get("referenceSibling")) if isinstance(place, dict) else None
    held = tree.parent_of(sibling) if sibling is not None else None
    if held is not None:
        return held[0].ident, held[1]
    if change.get("type") == SET_VALUE:
        return change.get("nodeToModify"), ""
    return None, ""


def described(change: Change, board: Board) -> tuple[str, str]:
    """Give what kind of change an edit made and the value it set."""
    if change.detach:
        return REMOVED, ""
    nodes, label = change.nodes, change.label
    if label == ITEMS:
        return ADDED, "\n".join(filter(None, (" ".join(filter(None, (fields["kind"], fields["text"]))) for fields in (item_fields(node, board) for node in nodes))))
    kind = CHANGES.get(label, OTHER_CHANGE)
    first = nodes[0] if nodes else None
    if kind == "Moved":
        return kind, f"{_number(_value(first, X))}, {_number(_value(first, Y))}"
    if kind == "Resized":
        return kind, " × ".join(filter(None, (_number(_value(first, WIDTH)), _number(_value(first, HEIGHT)))))
    if kind == "Edit stamp":
        when, by = _stamp(first, board)
        return kind, " by ".join(filter(None, (fmt_ts(when), by)))
    if kind == "Colour":
        return kind, colour_of(Node("", traits={label: nodes}))
    text = text_of(nodes)
    return ("Text" if text or kind == "Text" else kind), text or ", ".join(_number(node.payload) or str(node.payload) for node in nodes if node.payload is not NO_VALUE)


def _removed_ids(change: Mapping[str, Any]) -> list[Any]:
    """Give the IDs a detach names as the ends of what it removes."""
    source = change.get("source") or {}
    return [ident for end in ("start", "end") if (ident := (source.get(end) or {}).get("referenceSibling")) is not None]


def changes_in(board: Board, tree: Tree) -> tuple[list[Change], int]:
    """Give the changes in the stored edit messages, in order, with the number of messages that could not be read."""
    found: list[Change] = []
    unread = 0
    for message in board.messages:
        if message.get("type") != EDIT_MESSAGE:
            continue
        edit = edit_of(message.get("contents"))
        if edit is None:
            unread += LAST_EDITOR_KEY not in str(message.get("contents"))
            continue
        client = str(message.get("clientId") or "")
        by = person(board.clients.get(client, {})) or UNKNOWN_CLIENT.format(client=client[:SHORT_CLIENT])
        built: dict[Any, list[Node]] = {}
        for change in edit.get("changes") or []:
            if change.get("type") in (BUILD, COMPRESSED_BUILD):
                try:
                    built[change.get("destination")] = built_nodes(change, board.strings)
                except Unreadable:
                    built[change.get("destination")] = []
                continue
            removed = change.get("type") == DETACH and change.get("destination") is None
            if change.get("type") not in (INSERT, DETACH) or (removed and _target(change, tree)[1] != ITEMS):
                continue
            parent, label = _target(change, tree)
            nodes = built.get(change.get("source"), []) if change.get("type") == INSERT else []
            detach = change.get("type") == DETACH
            found.append(Change(message["sequenceNumber"], message.get("timestamp"), by, parent, label, nodes, detach, _removed_ids(change) if detach else []))
    return found, unread


def item_of_change(change: Change, tree: Tree) -> Node | None:
    """Give the item a change worked on, or the first it added."""
    if change.label == ITEMS:
        return change.nodes[0] if change.nodes else None
    return _item_above(tree, change.parent)


def edit_rows(board: Board, tree: Tree) -> tuple[Rows, int]:
    """List the stored edits, each change to a part of an item as a row, with the number of messages that could not be read."""
    rows: Rows = []
    before: dict[tuple[Any, str], str] = {}
    found, unread = changes_in(board, tree)
    for change in found:
        later = board.sequence is not None and change.sequence > board.sequence
        kind, value = described(change, board)
        key = (change.parent, change.label)
        rows.append(
            {
                "time": fmt_ts(change.time),
                "_time": ts_key(change.time),
                "row_type": ROW_LATER if later else ROW_EDIT,
                "kind": kind,
                "text": value,
                "before": before.get(key, "") if kind == "Text" else "",
                "item": item_label(_item_above(tree, change.parent) if change.label != ITEMS else None),
                "by": change.by,
                "sequence": change.sequence,
                "node": "" if change.parent is None else change.parent,
                "note": NOT_IN_SNAPSHOT if later else "",
            }
        )
        if kind == "Text":
            before[key] = value
    return rows, unread


def _readable_rows(board: Board) -> Rows:
    """List a board, its items and its stored edits as rows, raising an error when it cannot be read."""
    tree = stored_tree(board)
    shown = [item_fields(item, board) for item in items(tree)]
    edits, unread = edit_rows(board, tree)
    later = sum(row["row_type"] == ROW_LATER for row in edits)
    last = board.last_edit or {}
    note = BOARD_NOTE.format(created=fmt_ts(board.created) or "at an unknown time", items=len(shown), sequence=board.sequence if board.sequence is not None else "unknown", edits=len(edits), later=later)
    head: Row = {"time": fmt_ts(last.get("timestamp")), "_time": ts_key(last.get("timestamp")), "row_type": ROW_BOARD, "kind": "", "text": "", "by": person(_user(last)), "note": " ".join(filter(None, (note, board.note, UNREAD_MESSAGES.format(count=unread) if unread else "")))}
    rows = [head]
    for fields in shown:
        stamp = fields.pop("stamp")
        rows.append({"time": fmt_ts(stamp), "_time": ts_key(stamp), "row_type": ROW_ITEM, **fields})
    return rows + edits


def board_rows(board: Board, name: str) -> Rows:
    """List a board, its items and its stored edits as rows."""
    try:
        rows = _readable_rows(board)
    except (Unreadable, KeyError, TypeError, AttributeError) as failure:
        rows = [{"time": "", "_time": 0.0, "row_type": ROW_BOARD, "kind": "", "text": "", "note": UNREADABLE.format(error=failure)}]
    for number, row in enumerate(rows):
        row["board"], row["_order"] = name, number
        for column in ("before", "item", "by", "colour", "x", "y", "width", "height", "rotation", "sequence", "node", "note"):
            row.setdefault(column, "")
    return rows


def file_boards(path: str) -> list[Board]:
    """Read the boards stored in a .whiteboard file."""
    boards = board_from(file_parts(reading.read_bytes(path)), [])
    if not boards:
        raise Unreadable("no board is stored in it")
    return boards


def cached_boards(record: IdbRecord) -> list[Board]:
    """Read the boards of a document a browser cached."""
    snapshot = record.value["cachedObject"]["value"]
    return board_from(fluid.snapshot_files(snapshot).values(), snapshot.get("ops") or [])


def file_rows(path: str, rel: str) -> Rows:
    """Read the boards of a .whiteboard file into rows."""
    return [dict(row, path=path, source=rel, _board=number) for number, board in enumerate(file_boards(path)) for row in board_rows(board, Path(rel).name)]


def cached_rows(record: IdbRecord) -> Rows:
    """Read the boards of a document a browser cached into rows."""
    ident = str(record.value.get("fileId") or "")
    return [dict(row, path="", source=f"{record.database} / {record.store}", rec=record, document_id=ident, _board=number) for number, board in enumerate(cached_boards(record)) for row in board_rows(board, f"Cached whiteboard {ident[:SHORT_CLIENT]}…")]


def row_board(row: Mapping[str, Any], read_file: Callable[[str], list[Board]] = file_boards) -> Board:
    """Read again the board a table row came from."""
    boards = cached_boards(row["rec"]) if row.get("rec") is not None else read_file(row["path"])
    if not 0 <= row.get("_board", 0) < len(boards):
        raise Unreadable("the board is no longer stored where it was read from")
    return boards[row.get("_board", 0)]


def _rgba(node: Node | None) -> tuple[int, int, int, int] | None:
    """Give the red, green, blue and alpha of a stored colour."""
    if node is None:
        return None
    if node.definition == NAMED_COLOUR:
        stored = str(_value(node, COLOUR_VALUE) or "").strip()
        if found := HEX_COLOUR.match(stored):
            digits = found.group(1) + (found.group(2) or "ff")
            red, green, blue, alpha = (int(digits[number : number + 2], 16) for number in range(0, 8, 2))
            return red, green, blue, alpha
        numbers = [float(each) for each in COLOUR_NUMBERS.findall(stored)]
        if len(numbers) < 3:
            return None
        alpha = round(numbers[3] * OPAQUE) if len(numbers) > 3 and numbers[3] <= 1 else OPAQUE
        return round(numbers[0]), round(numbers[1]), round(numbers[2]), alpha
    rgba = next((each for each in walk(node) if each.definition == RGBA), None)
    channels = [_value(rgba, channel) for channel in CHANNELS]
    if rgba is None or not all(isinstance(each, (int, float)) for each in channels):
        return None
    red, green, blue, alpha = (round(each) for each in channels)
    return red, green, blue, alpha


def _float(value: Any) -> float | None:
    """Give a stored number as a float; None when it is not one."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def drawn_item(item: Node, unknown: frozenset[str] = frozenset(), touched: bool = False) -> Drawn:
    """Give what is needed to draw one item."""
    content = _child(item, CONTENT)
    position, size, stroke = _child(item, POSITION), _child(content, PICTURE_SIZE) or _child(item, SIZE), _child(content, STROKE)
    colour = next((_child(content, label) for label in sorted(COLOUR_TRAITS - {TEXT_COLOUR}) if _child(content, label) is not None), None)
    kind = KINDS.get(content.definition, OTHER_KIND) if content else OTHER_KIND
    shape = _child(content, SHAPE_TYPE)
    width, height = _float(_value(size, WIDTH)), _float(_value(size, HEIGHT))
    strokes = ink_strokes(content)
    if strokes:
        width, height = (max(point[axis] for points in strokes for point in points) for axis in (0, 1))
    elif content and content.definition in EMOJI:
        width = height = EMOJI_SIZE
    handle = _value(content, PICTURE_BLOB)
    blob = handle.get("blob") if isinstance(handle, dict) else None
    centred = kind in CENTRED_KINDS and width is not None and height is not None
    return Drawn(
        kind=kind,
        ident=item.ident,
        x=(_float(_value(position, X)) or 0.0) - (width / 2 if centred and width else 0.0),
        y=(_float(_value(position, Y)) or 0.0) - (height / 2 if centred and height else 0.0),
        width=width,
        height=height,
        rotation=_float(_value(item, ROTATION)) or 0.0,
        text=EMOJI.get(content.definition) or text_of([content]) if content else "",
        shape=SHAPE_TYPES.get(shape.definition, "") if shape else "",
        colour=ink_colour(content)[1] or colour_of(content),
        fill=_rgba(colour),
        stroke=ink_colour(content)[0] if strokes else _rgba(stroke),
        stroke_width=INK_WIDTH if strokes else _float(_value(stroke, STROKE_WIDTH)) or 0.0,
        strokes=strokes,
        picture=str(blob.get("url") or "").rsplit("/", 1)[-1] if isinstance(blob, dict) else "",
        text_colour=_rgba(_child(content, TEXT_COLOUR)),
        font_size=_float(_value(content, FONT_SIZE)),
        font_family=str(_value(content, FONT_FAMILY) or ""),
        font_weight=str(_value(content, FONT_WEIGHT) or ""),
        align=str(_value(item, ALIGN) or ""),
        unknown=unknown,
        touched=touched,
    )


def step_sequences(board: Board, changes: Sequence[Change]) -> list[int]:
    """Give the sequence numbers the board can be drawn at: before the first stored edit, then after each one."""
    numbers = sorted({change.sequence for change in changes})
    if not numbers:
        return [board.sequence] if board.sequence is not None else [0]
    return [numbers[0] - 1, *numbers]


def _copy(tree: Tree) -> Tree:
    """Give a copy of a tree that can be changed without changing the tree."""
    root = copy.deepcopy(tree.root)
    state = Tree(root)
    _index(state, root)
    return state


def _set(state: Tree, parent: Any, label: str, nodes: Sequence[Node]) -> None:
    """Put copies of nodes in a trait, in place of what it held."""
    owner = state.nodes.get(parent)
    if owner is None:
        return
    _forget(state, owner.traits.get(label, []))
    owner.traits[label] = copy.deepcopy(list(nodes))
    for node in owner.traits[label]:
        _index(state, node, owner, label)


def _drop_items(state: Tree, idents: Iterable[Any]) -> None:
    """Take items off the board by their IDs."""
    wanted = set(idents)
    for node in walk(state.root):
        if ITEMS in node.traits:
            gone = [child for child in node.traits[ITEMS] if child.ident in wanted]
            node.traits[ITEMS] = [child for child in node.traits[ITEMS] if child.ident not in wanted]
            _forget(state, gone)


def _apply_change(state: Tree, change: Change) -> None:
    """Apply a change to a board going forward."""
    if change.label == ITEMS and change.detach:
        _drop_items(state, change.removed)
    elif change.label == ITEMS and (owner := state.nodes.get(change.parent)) is not None:
        added = copy.deepcopy(change.nodes)
        owner.traits.setdefault(ITEMS, []).extend(added)
        for node in added:
            _index(state, node, owner, ITEMS)
    elif not change.detach:
        _set(state, change.parent, change.label, change.nodes)


def state_at(board: Board, tree: Tree, changes: Sequence[Change], sequence: int) -> BoardState:
    """Give the board as it stood after the edits up to a sequence number, as far as the stored data tells."""
    state = _copy(tree)
    stored = board.sequence if board.sequence is not None else max((change.sequence for change in changes), default=sequence)
    unknown: set[tuple[Any, str]] = set()
    notes: list[str] = []
    if sequence >= stored:
        for change in changes:
            if stored < change.sequence <= sequence:
                _apply_change(state, change)
    else:
        undone = [change for change in changes if sequence < change.sequence <= stored]
        for key in dict.fromkeys((change.parent, change.label) for change in undone if change.label != ITEMS and not change.detach):
            earlier = [change for change in changes if change.sequence <= sequence and (change.parent, change.label) == key and not change.detach]
            if earlier:
                _set(state, *key, earlier[-1].nodes)
            elif key[1] in PARTS:
                unknown.add(key)
        _drop_items(state, (node.ident for change in undone if change.label == ITEMS and not change.detach for node in change.nodes))
        removed = sum(len(change.removed) for change in undone if change.label == ITEMS and change.detach)
        if removed:
            notes.append(REMOVED_UNKNOWN.format(count=removed))
    parts: dict[Any, set[str]] = {}
    for parent, label in unknown:
        if (item := _item_above(state, parent)) is not None:
            parts.setdefault(id(item), set()).add(PARTS[label])
    now = [change for change in changes if change.sequence == sequence]
    touched = {id(item) for change in now for item in ([_item_above(state, node.ident) for node in change.nodes] if change.label == ITEMS else [_item_above(state, change.parent)]) if item is not None}
    shown = [drawn_item(item, frozenset(parts.get(id(item), ())), id(item) in touched) for item in items(state)]
    return BoardState(sequence, step_label(board, changes, sequence), shown, notes)


def step_label(board: Board, changes: Sequence[Change], sequence: int) -> str:
    """Describe the point a board is drawn at."""
    now = [change for change in changes if change.sequence == sequence]
    stored = [change.sequence for change in changes if board.sequence is None or change.sequence <= board.sequence]
    if not now:
        return STEP_START.format(sequence=min(stored)) if stored else STEP_AS_STORED.format(sequence=board.sequence if board.sequence is not None else "unknown")
    what = ", ".join(dict.fromkeys(described(change, board)[0] for change in now))
    label = STEP_EDIT.format(sequence=sequence, time=fmt_ts(now[0].time), by=now[0].by, what=what)
    if board.sequence is not None and sequence > board.sequence:
        return label + STEP_LATER
    return label + (STEP_STORED if stored and sequence == max(stored) else "")


def read(artifacts: Iterable[discover.Artifact], dumps: Iterable[IdbDump], owner: Callable[[str], Any] | None = None) -> tuple[Rows, str]:
    """Read every whiteboard file and cached whiteboard into rows, with a note on what was read."""
    rows: Rows = []
    failed: list[str] = []
    files = sorted((item for item in artifacts if item.kind == discover.KIND_OTHER and item.path.lower().endswith(discover.WHITEBOARD_SUFFIX)), key=lambda item: item.path.lower())
    for artifact in files:
        try:
            found = file_rows(artifact.path, artifact.rel)
        except (OSError, Unreadable) as failure:
            log.warning("The whiteboard %s could not be read: %s", artifact.path, failure)
            failed.append(f"{artifact.rel} ({failure})")
            continue
        rows += [dict(row, **({profiles.PROFILE: owner(artifact.path)} if owner else {})) for row in found]
    copies: dict[tuple[str, str], list[tuple[tuple[int, int], Rows]]] = {}
    for dump in dumps:
        for record in fluid.snapshots(dump.records):
            try:
                found = cached_rows(record)
                age = max(((board.sequence or 0, max((message["sequenceNumber"] for message in board.messages), default=0)) for board in cached_boards(record)), default=(0, 0))
            except (KeyError, TypeError, AttributeError, Unreadable) as failure:
                log.skipped("Cached whiteboard not read", f"{record.database} / {record.key_text[:60]}: {type(failure).__name__}: {failure}")
                continue
            if found:
                found = [dict(row, **({profiles.PROFILE: owner(dump.path)} if owner else {})) for row in found]
                copies.setdefault((dump.path, found[0]["document_id"]), []).append((age, found))
    cached = sum(map(len, copies.values()))
    for kept in copies.values():
        for number, ((sequence, _), found) in enumerate(sorted(kept, key=lambda each: each[0], reverse=True), 1):
            for row in found:
                row["_copy"] = number
                if number > 1:
                    row["board"] += OTHER_COPY.format(number=number, sequence=sequence)
            rows += found
    if not files and not cached:
        return [], NOT_FOUND
    note = READ_NOTE.format(files=len(files) - len(failed), cached=cached, items=sum(row["row_type"] == ROW_ITEM for row in rows), edits=sum(row["row_type"] in (ROW_EDIT, ROW_LATER) for row in rows))
    return rows, note + (f" COULD NOT BE READ: {'; '.join(failed)}." if failed else "")
