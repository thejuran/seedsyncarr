import {TestBed, fakeAsync, tick} from "@angular/core/testing";
import {Observable, of} from "rxjs";

import {BulkActionDispatcher} from "../../../../services/files/bulk-action-dispatcher.service";
import {FileSelectionService} from "../../../../services/files/file-selection.service";
import {BulkCommandService, BulkActionResult, BulkActionResponse, BulkFileResult} from "../../../../services/server/bulk-command.service";
import {ConfirmModalService} from "../../../../services/utils/confirm-modal.service";
import {NotificationService} from "../../../../services/utils/notification.service";
import {Notification} from "../../../../services/utils/notification";
import {Localization} from "../../../../common/localization";


function okResult(succeeded = 1, failed = 0): BulkActionResult {
    return new BulkActionResult(
        true,
        {results: [], summary: {total: succeeded + failed, succeeded, failed}} as BulkActionResponse,
        null
    );
}

function perFileResult(results: BulkFileResult[]): BulkActionResult {
    const failed = results.filter(r => !r.success).length;
    return new BulkActionResult(
        true,
        {results, summary: {total: results.length, succeeded: results.length - failed, failed}},
        null
    );
}

function failResult(message: string, status: number | null): BulkActionResult {
    return new BulkActionResult(false, null, message, status);
}


describe("BulkActionDispatcher", () => {
    let dispatcher: BulkActionDispatcher;
    let selection: FileSelectionService;
    let bulkCommand: {executeBulkAction: jasmine.Spy};
    let confirmModal: {confirm: jasmine.Spy};
    let notification: {show: jasmine.Spy; hide: jasmine.Spy};

    beforeEach(() => {
        bulkCommand = {
            executeBulkAction: jasmine.createSpy("executeBulkAction").and.returnValue(of(okResult()))
        };
        confirmModal = {
            confirm: jasmine.createSpy("confirm").and.returnValue(Promise.resolve(true))
        };
        notification = {
            show: jasmine.createSpy("show"),
            hide: jasmine.createSpy("hide")
        };

        TestBed.configureTestingModule({
            providers: [
                {provide: BulkCommandService, useValue: bulkCommand},
                {provide: ConfirmModalService, useValue: confirmModal},
                {provide: NotificationService, useValue: notification}
            ]
        });

        dispatcher = TestBed.inject(BulkActionDispatcher);
        selection = TestBed.inject(FileSelectionService);
        selection.clearSelection();
    });

    describe("action routing", () => {
        it("dispatchQueue forwards 'queue' and its file list", () => {
            dispatcher.dispatchQueue(["a", "b"]);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("queue", ["a", "b"]);
        });

        it("dispatchStop forwards 'stop'", () => {
            dispatcher.dispatchStop(["a"]);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("stop", ["a"]);
        });

        it("dispatchExtract forwards 'extract'", () => {
            dispatcher.dispatchExtract(["a"]);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("extract", ["a"]);
        });

        it("confirmAndDispatchDeleteLocal shows modal then dispatches on confirm", async () => {
            await dispatcher.confirmAndDispatchDeleteLocal(["a", "b"], /* selectedCount */ 3);

            expect(confirmModal.confirm).toHaveBeenCalled();
            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.skipCount).toBe(1);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("delete_local", ["a", "b"]);
        });

        it("confirmAndDispatchDeleteLocal skips dispatch when user cancels", async () => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));

            await dispatcher.confirmAndDispatchDeleteLocal(["a"], 1);

            expect(bulkCommand.executeBulkAction).not.toHaveBeenCalled();
        });

        it("confirmAndDispatchDeleteRemote passes the remote title", async () => {
            await dispatcher.confirmAndDispatchDeleteRemote(["a"], 1);

            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.title).toContain("Remote");
        });

        it("confirmAndDispatchDelete* omits skipCount when all selected are eligible", async () => {
            await dispatcher.confirmAndDispatchDeleteLocal(["a", "b"], /* selectedCount */ 2);

            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.skipCount).toBeUndefined();
        });
    });

    describe("concurrency gate", () => {
        it("inProgress starts false", () => {
            expect(dispatcher.inProgress()).toBe(false);
        });

        it("flips inProgress true while dispatch is in flight, back to false on completion", fakeAsync(() => {
            const pending = new Observable<BulkActionResult>(() => { /* never emits */ });
            bulkCommand.executeBulkAction.and.returnValue(pending);

            dispatcher.dispatchQueue(["a"]);
            expect(dispatcher.inProgress()).toBe(true);

            // Second attempt is gated
            dispatcher.dispatchQueue(["b"]);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(1);
        }));

        it("returns to !inProgress after a successful dispatch completes", fakeAsync(() => {
            dispatcher.dispatchQueue(["a"]);
            tick();
            expect(dispatcher.inProgress()).toBe(false);
        }));
    });

    describe("selection retention on failure", () => {
        it("preserves selection when errorStatus is a 5xx", fakeAsync(() => {
            selection.setSelection(["a", "b"]);
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Internal Server Error", 503)));

            dispatcher.dispatchQueue(["a", "b"]);
            tick();

            expect(selection.getSelectedCount()).toBe(2);
        }));

        it("preserves selection when errorStatus is 429 (rate limit)", fakeAsync(() => {
            selection.setSelection(["a"]);
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Too Many Requests", 429)));

            dispatcher.dispatchQueue(["a"]);
            tick();

            expect(selection.getSelectedCount()).toBe(1);
        }));

        it("preserves selection when errorStatus is 0 (network error)", fakeAsync(() => {
            selection.setSelection(["a"]);
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Network", 0)));

            dispatcher.dispatchQueue(["a"]);
            tick();

            expect(selection.getSelectedCount()).toBe(1);
        }));

        it("clears selection on permanent failure (HTTP 400)", fakeAsync(() => {
            selection.setSelection(["a", "b"]);
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Bad Request", 400)));

            dispatcher.dispatchQueue(["a", "b"]);
            tick();

            expect(selection.getSelectedCount()).toBe(0);
        }));

        it("clears selection on success", fakeAsync(() => {
            selection.setSelection(["a"]);
            bulkCommand.executeBulkAction.and.returnValue(of(okResult()));

            dispatcher.dispatchQueue(["a"]);
            tick();

            expect(selection.getSelectedCount()).toBe(0);
        }));
    });

    describe("notifications", () => {
        it("shows SUCCESS notification on all-succeeded response", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(3, 0)));

            dispatcher.dispatchQueue(["a", "b", "c"]);
            tick();

            expect(notification.show).toHaveBeenCalled();
            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.SUCCESS);
        }));

        it("shows WARNING notification on partial failure", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(2, 1)));

            dispatcher.dispatchQueue(["a", "b", "c"]);
            tick();

            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.WARNING);
        }));

        it("shows DANGER notification on failure", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Bad Request", 400)));

            dispatcher.dispatchQueue(["a"]);
            tick();

            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.DANGER);
        }));
    });

    describe("release of unverified transfers (428)", () => {
        const MIXED: BulkFileResult[] = [
            {file: "A", success: true},
            {file: "B", success: false, error: "Completion could not be verified: Still downloading", error_code: 428},
            {file: "C", success: false, error: "File 'C' not found", error_code: 404},
        ];

        it("asks for confirmation once with the verbatim message and the held files", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValues(of(perFileResult(MIXED)), of(okResult(1, 0)));

            dispatcher.dispatchQueue(["A", "B", "C"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.title).toBe(Localization.Modal.RELEASE_UNVERIFIED_TITLE);
            // Verbatim message followed by the preview of only the held file (B)
            expect(arg.body).toBe(
                "Completion could not be verified. Transfer and release this item anyway?\n\nB");
            expect(arg.okBtn).toBe("Release");
        }));

        it("re-sends queue with releaseUnverified for exactly the 428 files on confirm", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValues(of(perFileResult(MIXED)), of(okResult(1, 0)));

            dispatcher.dispatchQueue(["A", "B", "C"]);
            tick();

            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(2);
            expect(bulkCommand.executeBulkAction.calls.argsFor(0)).toEqual([jasmine.any(String), ["A", "B", "C"]]);
            expect(bulkCommand.executeBulkAction.calls.argsFor(1))
                .toEqual(["queue", ["B"], {releaseUnverified: true}]);
            expect(dispatcher.inProgress()).toBe(false);
        }));

        it("sends nothing more when the user cancels", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult(MIXED)));

            dispatcher.dispatchQueue(["A", "B", "C"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(1);
        }));

        it("never asks when no file needs confirmation", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                {file: "A", success: true},
                {file: "C", success: false, error: "not found", error_code: 404},
            ])));

            dispatcher.dispatchQueue(["A", "C"]);
            tick();

            expect(confirmModal.confirm).not.toHaveBeenCalled();
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(1);
        }));

        it("does not ask again when the release attempt itself returns 428", fakeAsync(() => {
            const held = perFileResult([MIXED[1]]);
            bulkCommand.executeBulkAction.and.returnValues(of(held), of(held));

            dispatcher.dispatchQueue(["B"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(2);
        }));

        it("only offers release for queue, not other actions", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult(MIXED)));

            dispatcher.dispatchStop(["A", "B", "C"]);
            tick();

            expect(confirmModal.confirm).not.toHaveBeenCalled();
        }));

        it("skips the partial-failure toast when every failure is a 428", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                {file: "A", success: true},
                MIXED[1],
            ])));

            dispatcher.dispatchQueue(["A", "B"]);
            tick();

            expect(notification.show).not.toHaveBeenCalled();
            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
        }));

        it("still shows the partial-failure toast when a non-428 failure is present", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult(MIXED)));

            dispatcher.dispatchQueue(["A", "B", "C"]);
            tick();

            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.WARNING);
        }));
    });

    describe("release question while the arr queue is still being read (428 + completion_pending)", () => {
        const PENDING =
            "SeedSyncarr is still reading the Sonarr or Radarr queue, so completion is not verified yet. " +
            "Try again in a moment, or transfer and release this item anyway?";
        const OLD = "Completion could not be verified. Transfer and release this item anyway?";
        const SUCCEEDED: BulkFileResult = {file: "A", success: true};
        const pending = (file: string): BulkFileResult => ({
            file, success: false, error: "Completion not verified yet", error_code: 428,
            error_kind: "completion_pending"
        });

        it("says the queue is still being read when the only held file is pending", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValues(
                of(perFileResult([SUCCEEDED, pending("B")])), of(okResult(1, 0)));

            dispatcher.dispatchQueue(["A", "B"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.title).toBe("Release unverified transfer");
            expect(arg.body).toBe(PENDING + "\n\nB");
            expect(arg.okBtn).toBe("Release");
        }));

        it("says the queue is still being read when every held file is pending", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValues(
                of(perFileResult([pending("B"), pending("C")])), of(okResult(2, 0)));

            dispatcher.dispatchQueue(["B", "C"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(confirmModal.confirm.calls.mostRecent().args[0].body).toBe(PENDING + "\n\nB\nC");
        }));

        it("Release re-sends queue with releaseUnverified for the pending files", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(true));
            bulkCommand.executeBulkAction.and.returnValues(
                of(perFileResult([SUCCEEDED, pending("B")])), of(okResult(1, 0)));

            dispatcher.dispatchQueue(["A", "B"]);
            tick();

            expect(bulkCommand.executeBulkAction).toHaveBeenCalledTimes(2);
            expect(bulkCommand.executeBulkAction.calls.argsFor(1))
                .toEqual(["queue", ["B"], {releaseUnverified: true}]);
        }));

        it("keeps the verbatim message when a pending file and an unverified file are mixed", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                pending("B"),
                {file: "C", success: false, error: "Completion could not be verified", error_code: 428},
            ])));

            dispatcher.dispatchQueue(["B", "C"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(confirmModal.confirm.calls.mostRecent().args[0].body).toBe(OLD + "\n\nB\nC");
        }));

        it("keeps the verbatim message for an unknown error_kind", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                {file: "B", success: false, error: "held", error_code: 428, error_kind: "something_else"},
            ])));

            dispatcher.dispatchQueue(["B"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(confirmModal.confirm.calls.mostRecent().args[0].body).toBe(OLD + "\n\nB");
        }));

        it("does not ask for a completion_pending that comes with another code", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                SUCCEEDED,
                {file: "B", success: false, error: "conflict", error_code: 409, error_kind: "completion_pending"},
            ])));

            dispatcher.dispatchQueue(["A", "B"]);
            tick();

            expect(confirmModal.confirm).not.toHaveBeenCalled();
            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.WARNING);
            expect(shown.text).toBe(Localization.Bulk.PARTIAL_QUEUED(1, 1));
            tick(5000);
        }));

        it("stays quiet when every failure is a pending 428", fakeAsync(() => {
            let answer: (value: boolean) => void = () => undefined;
            confirmModal.confirm.and.returnValue(new Promise<boolean>(resolve => { answer = resolve; }));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([SUCCEEDED, pending("B")])));

            dispatcher.dispatchQueue(["A", "B"]);
            tick();

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            expect(notification.show).not.toHaveBeenCalled();
            answer(false);
            tick();
        }));

        it("uses the pending text and still shows the partial-failure toast when another failure is not a 428",
            fakeAsync(() => {
                confirmModal.confirm.and.returnValue(Promise.resolve(false));
                bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                    SUCCEEDED,
                    pending("B"),
                    {file: "C", success: false, error: "File 'C' not found", error_code: 404},
                ])));

                dispatcher.dispatchQueue(["A", "B", "C"]);
                tick();

                expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
                expect(confirmModal.confirm.calls.mostRecent().args[0].body).toBe(PENDING + "\n\nB");
                const shown = notification.show.calls.mostRecent().args[0];
                expect(shown.level).toBe(Notification.Level.WARNING);
                tick(5000);
            }));
    });

    describe("delete staged copy", () => {
        const NOTE = "Files already in your downloads folder are not touched.";

        it("asks with the single-item text and no preview list for one name", async () => {
            await dispatcher.confirmAndDispatchDeleteStaged(["Pack"], 1);

            expect(confirmModal.confirm).toHaveBeenCalledTimes(1);
            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.title).toBe("Delete staged copy");
            expect(arg.body).toBe(`Delete the staged copy of Pack? ${NOTE}`);
            expect(arg.okBtn).toBe("Delete staged copy");
            expect(arg.okBtnClass).toBe("btn btn-outline-danger");
            expect(arg.skipCount).toBeUndefined();
        });

        it("asks with the plural text and the same preview as Delete Local for several names", async () => {
            await dispatcher.confirmAndDispatchDeleteLocal(["A", "B", "C"], 4);
            const localBody: string = confirmModal.confirm.calls.mostRecent().args[0].body;
            const preview = localBody.substring(localBody.indexOf("\n\n"));
            confirmModal.confirm.calls.reset();

            await dispatcher.confirmAndDispatchDeleteStaged(["A", "B", "C"], 4);

            const arg = confirmModal.confirm.calls.mostRecent().args[0];
            expect(arg.title).toBe("Delete staged copies");
            expect(arg.okBtn).toBe("Delete staged copies");
            expect(arg.okBtnClass).toBe("btn btn-outline-danger");
            expect(arg.body).toBe(`Delete the staged copies of 3 items? ${NOTE}` + preview);
            expect(preview).toBe("\n\nA\nB\nC");
            expect(arg.skipCount).toBe(1);
        });

        it("omits skipCount when every selected row is eligible", async () => {
            await dispatcher.confirmAndDispatchDeleteStaged(["A", "B"], 2);
            expect(confirmModal.confirm.calls.mostRecent().args[0].skipCount).toBeUndefined();
        });

        it("sends delete_staged with the names on confirm", async () => {
            await dispatcher.confirmAndDispatchDeleteStaged(["A", "B"], 2);
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("delete_staged", ["A", "B"]);
        });

        it("sends nothing on cancel", async () => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            await dispatcher.confirmAndDispatchDeleteStaged(["A"], 1);
            expect(bulkCommand.executeBulkAction).not.toHaveBeenCalled();
        });

        it("shows the staged success toast for one and for several", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(1, 0)));
            void dispatcher.confirmAndDispatchDeleteStaged(["A"], 1);
            tick();
            expect(notification.show.calls.mostRecent().args[0].text).toBe("Deleted 1 staged copy successfully");

            bulkCommand.executeBulkAction.and.returnValue(of(okResult(3, 0)));
            void dispatcher.confirmAndDispatchDeleteStaged(["A", "B", "C"], 3);
            tick();
            expect(notification.show.calls.mostRecent().args[0].text).toBe("Deleted 3 staged copies successfully");
        }));

        it("shows the staged partial toast", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(2, 1)));
            void dispatcher.confirmAndDispatchDeleteStaged(["A", "B", "C"], 3);
            tick();
            const shown = notification.show.calls.mostRecent().args[0];
            expect(shown.level).toBe(Notification.Level.WARNING);
            expect(shown.text).toBe("Deleted 2 staged copies. 1 failed.");
        }));
    });

    describe("dismiss notice", () => {
        it("sends dismiss_notice without asking", () => {
            dispatcher.dispatchDismissNotice(["A"]);
            expect(confirmModal.confirm).not.toHaveBeenCalled();
            expect(bulkCommand.executeBulkAction).toHaveBeenCalledWith("dismiss_notice", ["A"]);
        });

        it("shows the dismiss success toast", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(1, 0)));
            dispatcher.dispatchDismissNotice(["A"]);
            tick();
            expect(notification.show.calls.mostRecent().args[0].text).toBe("Dismissed 1 notice successfully");
        }));

        it("shows the dismiss partial toast", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(okResult(1, 1)));
            dispatcher.dispatchDismissNotice(["A", "B"]);
            tick();
            expect(notification.show.calls.mostRecent().args[0].text).toBe("Dismissed 1 notice. 1 failed.");
        }));
    });

    describe("queue refusals (code and error_kind together)", () => {
        const refused = (file: string, code: number, kind?: string): BulkFileResult =>
            kind === undefined
                ? {file, success: false, error: "server detail", error_code: code}
                : {file, success: false, error: "server detail", error_code: code, error_kind: kind};
        const GENERIC_ONE_QUEUED_TWO_FAILED = "Queued 1 file. 2 failed.";
        const GENERIC_NONE_QUEUED_ONE_FAILED = "Queued 0 files. 1 failed.";
        const GENERIC_NONE_QUEUED_TWO_FAILED = "Queued 0 files. 2 failed.";
        const STAGING_TEXT =
            "Not queued: new transfers are paused because the staging folder in your downloads folder " +
            "is unavailable — they resume automatically when it's back";

        function lastToast(): Notification {
            return notification.show.calls.mostRecent().args[0];
        }

        function queueWith(results: BulkFileResult[]): void {
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult(results)));
            dispatcher.dispatchQueue(results.map(r => r.file));
            tick();
        }

        it("names the item when the only requested file collides", fakeAsync(() => {
            queueWith([refused("Pack", 409, "collision")]);
            expect(lastToast().level).toBe(Notification.Level.WARNING);
            expect(lastToast().text).toBe(
                "Not queued: Pack is already in the downloads folder — move or delete it, then queue again");
        }));

        it("counts the items when several requested files all collide", fakeAsync(() => {
            queueWith([refused("A", 409, "collision"), refused("B", 409, "collision"), refused("C", 409, "collision")]);
            expect(lastToast().text).toBe(
                "Not queued: 3 items are already in the downloads folder — move or delete them, then queue again");
        }));

        it("uses the partial collision text when some were queued", fakeAsync(() => {
            queueWith([{file: "A", success: true}, refused("B", 409, "collision"), refused("C", 409, "collision")]);
            expect(lastToast().level).toBe(Notification.Level.WARNING);
            expect(lastToast().text).toBe(
                "Queued 1 file. 2 already in the downloads folder — move or delete them, then queue again");
        }));

        it("names the item when the only requested file is busy", fakeAsync(() => {
            queueWith([refused("Pack", 409, "busy")]);
            const toast = lastToast();
            expect(toast.level).toBe(Notification.Level.WARNING);
            expect(toast.text).toBe("Not queued: Pack is busy with another operation — try again in a moment");
            expect(notification.hide).not.toHaveBeenCalled();
            tick(5000);
            expect(notification.hide).toHaveBeenCalledWith(toast);
        }));

        it("counts the items when several requested files are busy", fakeAsync(() => {
            queueWith([refused("A", 409, "busy"), refused("B", 409, "busy"), refused("C", 409, "busy")]);
            expect(lastToast().text).toBe(
                "Not queued: 3 items are busy with another operation — try again in a moment");
        }));

        it("uses the partial busy text when some were queued", fakeAsync(() => {
            queueWith([{file: "A", success: true}, refused("B", 409, "busy"), refused("C", 409, "busy")]);
            expect(lastToast().level).toBe(Notification.Level.WARNING);
            expect(lastToast().text).toBe(
                "Queued 1 file. 2 busy with another operation — try again in a moment");
        }));

        it("WR-05 regression: a 409 without error_kind never says move or delete", fakeAsync(() => {
            queueWith([refused("Pack", 409)]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
            expect(lastToast().text).not.toContain("move or delete");
        }));

        it("uses the generic text for an unknown error_kind", fakeAsync(() => {
            queueWith([refused("Pack", 409, "something_else")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
        }));

        it("uses the generic text when collision and busy are mixed", fakeAsync(() => {
            queueWith([refused("A", 409, "collision"), refused("B", 409, "busy")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_TWO_FAILED);
            expect(lastToast().text).not.toContain("move or delete");
        }));

        it("mismatch: collision with 503 uses the generic text", fakeAsync(() => {
            queueWith([refused("Pack", 503, "collision")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
            expect(lastToast().text).not.toContain("move or delete");
        }));

        it("mismatch: collision with 500 uses the generic text", fakeAsync(() => {
            queueWith([refused("Pack", 500, "collision")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
            expect(lastToast().text).not.toContain("move or delete");
        }));

        it("mismatch: busy with 503 uses the generic text", fakeAsync(() => {
            queueWith([refused("Pack", 503, "busy")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
        }));

        it("mismatch: staging_unavailable with 409 uses the generic text", fakeAsync(() => {
            queueWith([refused("Pack", 409, "staging_unavailable")]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_ONE_FAILED);
        }));

        it("shows the staging-folder text for one item refused with 503 staging_unavailable", fakeAsync(() => {
            queueWith([refused("Pack", 503, "staging_unavailable")]);
            const toast = lastToast();
            expect(toast.level).toBe(Notification.Level.WARNING);
            expect(toast.text).toBe(STAGING_TEXT);
            expect(toast.text).not.toContain("move or delete");
            expect(toast.text).not.toContain("safe moves");
            tick(5000);
            expect(notification.hide).toHaveBeenCalledWith(toast);
        }));

        it("shows the staging-folder text for several items", fakeAsync(() => {
            queueWith([
                refused("A", 503, "staging_unavailable"), refused("B", 503, "staging_unavailable"),
                refused("C", 503, "staging_unavailable")
            ]);
            expect(lastToast().text).toBe(STAGING_TEXT);
        }));

        it("shows the staging-folder text when some were queued", fakeAsync(() => {
            queueWith([
                {file: "A", success: true}, refused("B", 503, "staging_unavailable"),
                refused("C", 503, "staging_unavailable")
            ]);
            expect(lastToast().text).toBe(STAGING_TEXT);
            expect(lastToast().text).not.toContain("move or delete");
            expect(lastToast().text).not.toContain("safe moves");
        }));

        it("uses the generic text when staging_unavailable and a bare 503 are mixed", fakeAsync(() => {
            queueWith([refused("A", 503, "staging_unavailable"), refused("B", 503)]);
            expect(lastToast().text).toBe(GENERIC_NONE_QUEUED_TWO_FAILED);
        }));

        it("shows the paused text when every failure is 503 without a reason", fakeAsync(() => {
            queueWith([refused("A", 503), refused("B", 503)]);
            expect(lastToast().level).toBe(Notification.Level.WARNING);
            expect(lastToast().text).toBe(
                "Not queued: new transfers are paused because safe moves into the downloads folder aren't available");
        }));

        it("keeps the generic partial text when 409 and 500 are mixed", fakeAsync(() => {
            queueWith([{file: "A", success: true}, refused("B", 409), refused("C", 500)]);
            expect(lastToast().text).toBe(GENERIC_ONE_QUEUED_TWO_FAILED);
        }));

        it("still stays quiet when every failure needs confirmation", fakeAsync(() => {
            confirmModal.confirm.and.returnValue(Promise.resolve(false));
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([
                {file: "A", success: true}, refused("B", 428)
            ])));
            dispatcher.dispatchQueue(["A", "B"]);
            tick();
            expect(notification.show).not.toHaveBeenCalled();
        }));

        it("applies to queue only: a delete_local 409 keeps the partial text", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(perFileResult([refused("Pack", 409, "collision")])));
            void dispatcher.confirmAndDispatchDeleteLocal(["Pack"], 1);
            tick();
            expect(lastToast().text).toBe("Deleted 0 local files. 1 failed.");
        }));
    });

    describe("selection-lock contract", () => {
        it("holds the selection-service operation lock for the duration of a dispatch", fakeAsync(() => {
            const pending = new Observable<BulkActionResult>(() => { /* hang */ });
            bulkCommand.executeBulkAction.and.returnValue(pending);

            dispatcher.dispatchQueue(["a"]);
            expect(selection.operationInProgress()).toBe(true);
        }));

        it("releases the selection-service operation lock after success", fakeAsync(() => {
            dispatcher.dispatchQueue(["a"]);
            tick();
            expect(selection.operationInProgress()).toBe(false);
        }));

        it("releases the selection-service operation lock after failure", fakeAsync(() => {
            bulkCommand.executeBulkAction.and.returnValue(of(failResult("Bad Request", 400)));

            dispatcher.dispatchQueue(["a"]);
            tick();

            expect(selection.operationInProgress()).toBe(false);
        }));
    });
});
