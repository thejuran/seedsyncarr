import {Localization} from "../../../common/localization";


describe("Localization", () => {

    describe("Held labels", () => {
        const expected: [string, string][] = [
            ["collision",
                "Already in downloads folder — move or delete it and SeedSyncarr will finish automatically"],
            ["source_gone", "Removed from seedbox before it could be checked"],
            ["publish_failed", "Couldn't move into the downloads folder"],
            ["staged_invalid", "Staged copy didn't match the seedbox"],
            ["safe_publish_unavailable",
                "Safe move into the downloads folder isn't available — new transfers are paused"],
            ["unverified", "Couldn't confirm ownership of the copy in downloads. It won't be auto-deleted."],
        ];

        for (const [code, label] of expected) {
            it(`labels ${code} with the owner's wording`, () => {
                expect(Localization.Held.label(code)).toBe(label);
            });
        }

        it("uses an em dash (U+2014) in the collision label", () => {
            expect(Localization.Held.label("collision")).toContain("—");
            expect(Localization.Held.label("collision")).not.toContain(" - ");
        });

        it("falls back to the code for an unknown reason", () => {
            expect(Localization.Held.label("something_new")).toBe("something_new");
        });

        it("does not resolve prototype keys", () => {
            expect(Localization.Held.label("toString")).toBe("toString");
            expect(Localization.Held.label("constructor")).toBe("constructor");
        });
    });

    describe("Bulk staged and notice toasts", () => {
        it("pluralises staged copy deletion", () => {
            expect(Localization.Bulk.SUCCESS_DELETED_STAGED(1)).toBe("Deleted 1 staged copy successfully");
            expect(Localization.Bulk.SUCCESS_DELETED_STAGED(3)).toBe("Deleted 3 staged copies successfully");
            expect(Localization.Bulk.PARTIAL_DELETED_STAGED(1, 2)).toBe("Deleted 1 staged copy. 2 failed.");
            expect(Localization.Bulk.PARTIAL_DELETED_STAGED(2, 1)).toBe("Deleted 2 staged copies. 1 failed.");
        });

        it("pluralises notice dismissal", () => {
            expect(Localization.Bulk.SUCCESS_DISMISSED_NOTICE(1)).toBe("Dismissed 1 notice successfully");
            expect(Localization.Bulk.SUCCESS_DISMISSED_NOTICE(2)).toBe("Dismissed 2 notices successfully");
            expect(Localization.Bulk.PARTIAL_DISMISSED_NOTICE(1, 1)).toBe("Dismissed 1 notice. 1 failed.");
        });

        it("explains a collision refusal", () => {
            expect(Localization.Bulk.COLLISION_NOT_QUEUED_ONE("Pack")).toBe(
                "Not queued: Pack is already in the downloads folder — move or delete it, then queue again");
            expect(Localization.Bulk.COLLISION_NOT_QUEUED_MANY(3)).toBe(
                "Not queued: 3 items are already in the downloads folder — move or delete them, then queue again");
            expect(Localization.Bulk.COLLISION_PARTIAL_QUEUED(1, 2)).toBe(
                "Queued 1 file. 2 already in the downloads folder — move or delete them, then queue again");
            expect(Localization.Bulk.COLLISION_PARTIAL_QUEUED(2, 1)).toMatch(/^Queued 2 files\. 1 already/);
        });

        it("explains paused transfers", () => {
            expect(Localization.Bulk.TRANSFERS_PAUSED_NOT_QUEUED).toBe(
                "Not queued: new transfers are paused because safe moves into the downloads folder aren't available");
        });

        it("explains a busy refusal", () => {
            expect(Localization.Bulk.BUSY_NOT_QUEUED_ONE("Pack")).toBe(
                "Not queued: Pack is busy with another operation \u2014 try again in a moment");
            expect(Localization.Bulk.BUSY_NOT_QUEUED_MANY(3)).toBe(
                "Not queued: 3 items are busy with another operation \u2014 try again in a moment");
            expect(Localization.Bulk.BUSY_PARTIAL_QUEUED(1, 2)).toBe(
                "Queued 1 file. 2 busy with another operation \u2014 try again in a moment");
            expect(Localization.Bulk.BUSY_PARTIAL_QUEUED(2, 1)).toBe(
                "Queued 2 files. 1 busy with another operation \u2014 try again in a moment");
        });

        it("explains an unavailable staging folder", () => {
            expect(Localization.Bulk.STAGING_UNAVAILABLE_NOT_QUEUED).toBe(
                "Not queued: new transfers are paused because the staging folder in your downloads folder " +
                "is unavailable \u2014 they resume automatically when it's back");
        });
    });

    describe("Delete staged confirm", () => {
        it("pluralises the title and button", () => {
            expect(Localization.Modal.DELETE_STAGED_TITLE(1)).toBe("Delete staged copy");
            expect(Localization.Modal.DELETE_STAGED_OK(1)).toBe("Delete staged copy");
            expect(Localization.Modal.DELETE_STAGED_TITLE(2)).toBe("Delete staged copies");
            expect(Localization.Modal.DELETE_STAGED_OK(2)).toBe("Delete staged copies");
        });

        it("reassures that downloads are not touched", () => {
            expect(Localization.Modal.DELETE_STAGED_MESSAGE_ONE("Pack")).toBe(
                "Delete the staged copy of Pack? Files already in your downloads folder are not touched.");
            expect(Localization.Modal.DELETE_STAGED_MESSAGE_MANY(3)).toBe(
                "Delete the staged copies of 3 items? Files already in your downloads folder are not touched.");
        });
    });

    describe("Safe publish notification", () => {
        it("explains the pause", () => {
            expect(Localization.Notification.SAFE_PUBLISH_UNAVAILABLE).toBe(
                "SeedSyncarr can't safely move finished downloads into your downloads folder, so new " +
                "transfers are paused. Queued items and staged copies are kept. Check the server log for details.");
        });
    });

    describe("Staging folder notification", () => {
        it("says new transfers are paused until the staging folder is back", () => {
            expect(Localization.Notification.STAGING_UNAVAILABLE).toBe(
                "New transfers are paused because the staging folder in your downloads folder is unavailable. " +
                "They resume automatically when it's back.");
        });
    });
});
