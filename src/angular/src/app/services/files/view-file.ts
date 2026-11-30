import {Record} from "immutable";

/**
 * View file
 * Represents the View Model
 */
interface IViewFile {
    name: string | null;
    isDir: boolean | null;
    localSize: number | null;
    remoteSize: number | null;
    percentDownloaded: number | null;
    status: ViewFile.Status | null;
    downloadingSpeed: number | null;
    eta: number | null;
    fullPath: string | null;
    isArchive: boolean | null;  // corresponds to is_extractable in ModelFile
    isSelected: boolean | null;
    isQueueable: boolean | null;
    isStoppable: boolean | null;
    // whether file can be queued for extraction (independent of isArchive)
    isExtractable: boolean | null;
    isLocallyDeletable: boolean | null;
    isRemotelyDeletable: boolean | null;
    // timestamps
    localCreatedTimestamp: Date | null;
    localModifiedTimestamp: Date | null;
    remoteCreatedTimestamp: Date | null;
    remoteModifiedTimestamp: Date | null;
    importStatus: ViewFile.ImportStatus | null;
    // Completion-gate hold reason code (e.g. "still_downloading"), null when not held
    holdReason: string | null;
    // Held reason code (e.g. "collision"), null when not held
    stagedReason: string | null;
    // Measured staged size; null when nothing is staged or it could not be measured
    stagedSize: number | null;
    stagedStopped: boolean | null;
    // Whether the server holds a staged copy of this file
    hasStagedCopy: boolean | null;
    isStagedDeletable: boolean | null;
    isNoticeDismissible: boolean | null;
}

// Boiler plate code to set up an immutable class
const DefaultViewFile: IViewFile = {
    name: null,
    isDir: null,
    localSize: null,
    remoteSize: null,
    percentDownloaded: null,
    status: null,
    downloadingSpeed: null,
    eta: null,
    fullPath: null,
    isArchive: null,
    isSelected: null,
    isQueueable: null,
    isStoppable: null,
    isExtractable: null,
    isLocallyDeletable: null,
    isRemotelyDeletable: null,
    localCreatedTimestamp: null,
    localModifiedTimestamp: null,
    remoteCreatedTimestamp: null,
    remoteModifiedTimestamp: null,
    importStatus: null,
    holdReason: null,
    stagedReason: null,
    stagedSize: null,
    stagedStopped: null,
    hasStagedCopy: null,
    isStagedDeletable: null,
    isNoticeDismissible: null
};
const ViewFileRecord = Record(DefaultViewFile);

/**
 * Immutable class that implements the interface
 */
export class ViewFile extends ViewFileRecord implements IViewFile {
    name!: string | null;
    isDir!: boolean | null;
    localSize!: number | null;
    remoteSize!: number | null;
    percentDownloaded!: number | null;
    status!: ViewFile.Status | null;
    downloadingSpeed!: number | null;
    eta!: number | null;
    fullPath!: string | null;
    isArchive!: boolean | null;
    isSelected!: boolean | null;
    isQueueable!: boolean | null;
    isStoppable!: boolean | null;
    isExtractable!: boolean | null;
    isLocallyDeletable!: boolean | null;
    isRemotelyDeletable!: boolean | null;
    localCreatedTimestamp!: Date | null;
    localModifiedTimestamp!: Date | null;
    remoteCreatedTimestamp!: Date | null;
    remoteModifiedTimestamp!: Date | null;
    importStatus!: ViewFile.ImportStatus | null;
    holdReason!: string | null;
    stagedReason!: string | null;
    stagedSize!: number | null;
    stagedStopped!: boolean | null;
    hasStagedCopy!: boolean | null;
    isStagedDeletable!: boolean | null;
    isNoticeDismissible!: boolean | null;

    constructor(props: Partial<ViewFile>) {
        super(props);
    }
}

export namespace ViewFile {
    export enum Status {
        DEFAULT         = "default",
        QUEUED          = "queued",
        DOWNLOADING     = "downloading",
        DOWNLOADED      = "downloaded",
        STOPPED         = "stopped",
        DELETED         = "deleted",
        EXTRACTING      = "extracting",
        EXTRACTED       = "extracted",
        HELD            = "held"
    }

    export enum ImportStatus {
        NONE                = "none",
        IMPORTED            = "imported"
    }
}
