export class Localization {
    static Error = class {
        public static readonly SERVER_DISCONNECTED = "Lost connection to the SeedSyncarr service.";
    };

    static Notification = class {
        public static readonly CONFIG_RESTART = "Restart the app to apply new settings.";
        public static readonly CONFIG_VALUE_BLANK =
            (section: string, option: string): string => `Setting ${section}.${option} cannot be blank.`;

        public static readonly AUTOQUEUE_PATTERN_EMPTY = "Cannot add an empty autoqueue pattern.";

        public static readonly STATUS_CONNECTION_WAITING = "Waiting for SeedSyncarr service to respond...";
        public static readonly STATUS_REMOTE_SCAN_WAITING = "Waiting for remote server to respond...";
        public static readonly STATUS_REMOTE_SERVER_ERROR = (error: string): string =>
            `Lost connection to remote server. Retrying automatically.${error ? " " + error : ""}`;

        public static readonly NEW_VERSION_AVAILABLE = (url: string): string =>
            `A new version of SeedSyncarr is available! Visit ${url} to grab the latest version.`;

        public static readonly SAFE_PUBLISH_UNAVAILABLE =
            "SeedSyncarr can't safely move finished downloads into your downloads folder, so new " +
            "transfers are paused. Queued items and staged copies are kept. Check the server log for details.";

        public static readonly STAGING_UNAVAILABLE =
            "New transfers are paused because the staging folder in your downloads folder is unavailable. " +
            "They resume automatically when it's back.";
    };

    static Modal = class {
        public static readonly DELETE_LOCAL_TITLE = "Delete Local File";
        public static readonly DELETE_LOCAL_MESSAGE =
            (name: string): string => `Are you sure you want to delete "${name}" from the local server?`;

        public static readonly DELETE_REMOTE_TITLE = "Delete Remote File";
        public static readonly DELETE_REMOTE_MESSAGE =
            (name: string): string => `Are you sure you want to delete "${name}" from the remote server?`;

        // Bulk action confirmations
        public static readonly BULK_DELETE_LOCAL_TITLE = "Delete Local Files";
        public static readonly BULK_DELETE_LOCAL_MESSAGE =
            (count: number): string => {
                const plural = count === 1 ? "" : "s";
                return `Are you sure you want to delete ${count} file${plural} from the local server?`;
            };

        public static readonly BULK_DELETE_REMOTE_TITLE = "Delete Remote Files";
        public static readonly BULK_DELETE_REMOTE_MESSAGE =
            (count: number): string => {
                const plural = count === 1 ? "" : "s";
                return `Are you sure you want to delete ${count} file${plural} ` +
                    `from the remote server? This cannot be undone.`;
            };

        // Manual release of a transfer whose download completion could not be verified
        public static readonly RELEASE_UNVERIFIED_TITLE = "Release unverified transfer";
        public static readonly RELEASE_UNVERIFIED_MESSAGE =
            "Completion could not be verified. Transfer and release this item anyway?";
        // Shown instead when every listed file was refused only because the
        // Sonarr or Radarr queue is still being read (error_kind completion_pending).
        public static readonly RELEASE_PENDING_MESSAGE =
            "SeedSyncarr is still reading the Sonarr or Radarr queue, so completion is not verified yet. " +
            "Try again in a moment, or transfer and release this item anyway?";

        // Deleting the staged copy of a transfer; never touches the downloads folder
        public static readonly DELETE_STAGED_TITLE = (count: number): string =>
            `Delete staged ${count === 1 ? "copy" : "copies"}`;
        public static readonly DELETE_STAGED_MESSAGE_ONE = (name: string): string =>
            `Delete the staged copy of ${name}? Files already in your downloads folder are not touched.`;
        public static readonly DELETE_STAGED_MESSAGE_MANY = (count: number): string =>
            `Delete the staged copies of ${count} items? Files already in your downloads folder are not touched.`;
        public static readonly DELETE_STAGED_OK = (count: number): string =>
            `Delete staged ${count === 1 ? "copy" : "copies"}`;
    };

    // Display labels for the reasons the completion gate holds a file back
    static Hold = class {
        public static readonly LABELS: Readonly<Record<string, string>> = {
            sonarr_unavailable: "Sonarr unavailable",
            radarr_unavailable: "Radarr unavailable",
            ambiguous_match: "Ambiguous match",
            still_downloading: "Still downloading",
            no_queue_entry: "No matching queue entry",
        };

        public static readonly label = (code: string): string =>
            Object.prototype.hasOwnProperty.call(Localization.Hold.LABELS, code)
                ? Localization.Hold.LABELS[code]
                : code;
    };

    // Display labels for why a transfer is Held (finished or stopped, not moved into downloads)
    static Held = class {
        public static readonly LABELS: Readonly<Record<string, string>> = {
            collision: "Already in downloads folder — move or delete it and SeedSyncarr will finish automatically",
            source_gone: "Removed from seedbox before it could be checked",
            publish_failed: "Couldn't move into the downloads folder",
            staged_invalid: "Staged copy didn't match the seedbox",
            safe_publish_unavailable: "Safe move into the downloads folder isn't available — new transfers are paused",
            unverified: "Couldn't confirm ownership of the copy in downloads. It won't be auto-deleted.",
        };

        public static readonly label = (code: string): string =>
            Object.prototype.hasOwnProperty.call(Localization.Held.LABELS, code)
                ? Localization.Held.LABELS[code]
                : code;
    };

    static Bulk = class {
        // Success messages
        public static readonly SUCCESS_QUEUED = (count: number): string =>
            `Queued ${count} file${count === 1 ? "" : "s"} successfully`;
        public static readonly SUCCESS_STOPPED = (count: number): string =>
            `Stopped ${count} file${count === 1 ? "" : "s"} successfully`;
        public static readonly SUCCESS_EXTRACTED = (count: number): string =>
            `Extracted ${count} file${count === 1 ? "" : "s"} successfully`;
        public static readonly SUCCESS_DELETED_LOCAL = (count: number): string =>
            `Deleted ${count} local file${count === 1 ? "" : "s"} successfully`;
        public static readonly SUCCESS_DELETED_REMOTE = (count: number): string =>
            `Deleted ${count} remote file${count === 1 ? "" : "s"} successfully`;
        public static readonly SUCCESS_DELETED_STAGED = (count: number): string =>
            `Deleted ${count} staged ${count === 1 ? "copy" : "copies"} successfully`;
        public static readonly SUCCESS_DISMISSED_NOTICE = (count: number): string =>
            `Dismissed ${count} notice${count === 1 ? "" : "s"} successfully`;

        // Partial failure messages
        public static readonly PARTIAL_QUEUED = (succeeded: number, failed: number): string =>
            `Queued ${succeeded} file${succeeded === 1 ? "" : "s"}. ${failed} failed.`;
        public static readonly PARTIAL_STOPPED = (succeeded: number, failed: number): string =>
            `Stopped ${succeeded} file${succeeded === 1 ? "" : "s"}. ${failed} failed.`;
        public static readonly PARTIAL_EXTRACTED = (succeeded: number, failed: number): string =>
            `Extracted ${succeeded} file${succeeded === 1 ? "" : "s"}. ${failed} failed.`;
        public static readonly PARTIAL_DELETED_LOCAL = (succeeded: number, failed: number): string =>
            `Deleted ${succeeded} local file${succeeded === 1 ? "" : "s"}. ${failed} failed.`;
        public static readonly PARTIAL_DELETED_REMOTE = (succeeded: number, failed: number): string =>
            `Deleted ${succeeded} remote file${succeeded === 1 ? "" : "s"}. ${failed} failed.`;
        public static readonly PARTIAL_DELETED_STAGED = (succeeded: number, failed: number): string =>
            `Deleted ${succeeded} staged ${succeeded === 1 ? "copy" : "copies"}. ${failed} failed.`;
        public static readonly PARTIAL_DISMISSED_NOTICE = (succeeded: number, failed: number): string =>
            `Dismissed ${succeeded} notice${succeeded === 1 ? "" : "s"}. ${failed} failed.`;

        // Queue refusals: the item is already in the downloads folder, the item is busy with
        // another operation, new transfers are paused (safe moves unavailable), or the staging
        // folder in the downloads folder is unavailable
        public static readonly COLLISION_NOT_QUEUED_ONE = (name: string): string =>
            `Not queued: ${name} is already in the downloads folder — move or delete it, then queue again`;
        public static readonly COLLISION_NOT_QUEUED_MANY = (count: number): string =>
            `Not queued: ${count} items are already in the downloads folder — move or delete them, then queue again`;
        public static readonly COLLISION_PARTIAL_QUEUED = (succeeded: number, failed: number): string =>
            `Queued ${succeeded} file${succeeded === 1 ? "" : "s"}. ${failed} already in the downloads folder ` +
            `— move or delete them, then queue again`;
        public static readonly TRANSFERS_PAUSED_NOT_QUEUED =
            "Not queued: new transfers are paused because safe moves into the downloads folder aren't available";
        public static readonly BUSY_NOT_QUEUED_ONE = (name: string): string =>
            `Not queued: ${name} is busy with another operation — try again in a moment`;
        public static readonly BUSY_NOT_QUEUED_MANY = (count: number): string =>
            `Not queued: ${count} items are busy with another operation — try again in a moment`;
        public static readonly BUSY_PARTIAL_QUEUED = (succeeded: number, failed: number): string =>
            `Queued ${succeeded} file${succeeded === 1 ? "" : "s"}. ${failed} busy with another operation ` +
            `— try again in a moment`;
        public static readonly STAGING_UNAVAILABLE_NOT_QUEUED =
            "Not queued: new transfers are paused because the staging folder in your downloads folder " +
            "is unavailable — they resume automatically when it's back";

        // Error messages
        public static readonly ERROR = (message: string): string =>
            `Bulk action failed: ${message}`;
        public static readonly ERROR_RETRY = (message: string): string =>
            `${message} Please re-select files and try again.`;
        public static readonly ERROR_TRANSIENT = (message: string): string =>
            `${message} Selection preserved — please try again.`;
    };

    static Log = class {
        public static readonly CONNECTED = "Connected to service";
        public static readonly DISCONNECTED = "Lost connection to service";
    };
}
