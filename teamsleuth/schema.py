import re
from collections import Counter

from teamsleuth.teams import MESSAGE_STORES, db_parts, store_key

CLASSIC_PREFIX = "skypexspaces-"
CLASSIC_MIN_RECORDS = 20
TESTED_V8 = 16
EMPTY_SHARE = 0.5
MIN_MESSAGES = 20
UNKNOWN_LISTED = 8
V8_FLAG_RE = re.compile(r"^v8-format-(\d+)$")
CONVERSATION_STORE = ("conversation-manager", "conversations")
KNOWN_MANAGERS = frozenset(
    {
        "PlatformAppsCacheDataManager", "activity-manager", "app-definition-images-manager", "app-definitions-manager", "app-policy-manager",
        "app-suggestions-manager", "apps-rating-tracker-manager", "apps-usage-manager", "artifacts-manager", "buddy-manager", "calendar",
        "call-history-manager", "capiv3-contacts-manager", "channel-info-pane-manager", "chat-info-pane-manager", "chat-installed-apps-manager",
        "consumption-horizon-manager", "conversation-folder-manager", "conversation-manager", "discover-surface-manager", "emoji-manager",
        "esp-state-manager", "files-mru-manager", "files-thumbnail-blob-content-manager", "mentions-manager", "messaging-slice-manager",
        "p2p-shared-manager", "people-targeting-manager", "personal-attendant-manager", "platform-store-manager", "policies-manager",
        "priority-contacts-manager", "profiles", "recommendedteams", "replychain-manager", "replychain-metadata-manager", "sensitivitylabel",
        "streams-replychain-manager", "substrate-suggestions-manager", "syncstate-manager", "tabs-adaptor-manager", "team-installed-apps-manager",
        "tenant-manager", "translation-manager", "user-feature-settings-manager", "user-installed-apps-manager", "user-preferences-manager",
    }
)


def schema_warnings(case):
    records = [record for dump in case.dumps if dump.kind == "indexeddb" for record in dump.records]
    warnings = []
    for database, count in Counter(record.database for record in records if record.database.startswith(CLASSIC_PREFIX)).items():
        if count >= CLASSIC_MIN_RECORDS:
            warnings.append(
                f"Classic (Electron) Teams data was found: {count:,} records in the database {database}. This program interprets new Teams, so the conversations, messages and people of classic Teams are not extracted. The records are still in Raw records, Search and the Web cache."
            )
    stores = Counter(store_key(record) for record in records)
    if stores[CONVERSATION_STORE] and not case.conversations:
        warnings.append(f"{stores[CONVERSATION_STORE]:,} conversation records were read but no conversation could be built from them. This Teams version probably stores them in a layout this program does not know; use Raw records.")
    message_records = sum(count for store, count in stores.items() if store in MESSAGE_STORES)
    if message_records and not case.messages:
        warnings.append(f"{message_records:,} message records were read but no message could be built from them. This Teams version probably stores them in a layout this program does not know; use Raw records.")
    if len(case.messages) >= MIN_MESSAGES and sum(1 for message in case.messages if not message["time"]) > EMPTY_SHARE * len(case.messages):
        warnings.append("Most messages have no time stamp, which suggests the message layout of this Teams version differs from the one this program was written for. Check the messages against Raw records.")
    unknown = Counter(manager for manager in (db_parts(record.database)[0] for record in records) if manager and manager not in KNOWN_MANAGERS)
    if unknown:
        listed = ", ".join(f"{name} ({count:,})" for name, count in unknown.most_common(UNKNOWN_LISTED))
        warnings.append(f"{len(unknown):,} Teams data store(s) were not seen in the data this program was developed with, so they are shown only as raw records: {listed}{' …' if len(unknown) > UNKNOWN_LISTED else ''}. A newer Teams version may have added data this program does not interpret.")
    newest = max((int(found.group(1)) for dump in case.dumps for record in dump.records for flag in record.flags if (found := V8_FLAG_RE.match(flag))), default=0)
    if newest > TESTED_V8:
        warnings.append(f"Some records use V8 serialization format {newest}; this program was tested with formats up to {TESTED_V8}. Check decoded values against the original application.")
    return warnings
