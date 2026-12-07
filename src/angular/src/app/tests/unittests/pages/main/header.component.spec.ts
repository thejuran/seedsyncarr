import {ComponentFixture, TestBed} from "@angular/core/testing";
import {BehaviorSubject} from "rxjs";

import {HeaderComponent} from "../../../../pages/main/header.component";
import {LoggerService} from "../../../../services/utils/logger.service";
import {NotificationService} from "../../../../services/utils/notification.service";
import {Notification} from "../../../../services/utils/notification";
import {StreamServiceRegistry} from "../../../../services/base/stream-service.registry";
import {ServerStatus} from "../../../../services/server/server-status";
import {Localization} from "../../../../common/localization";


function makeStatus(opts: {
    up?: boolean;
    safePublishAvailable?: boolean;
    stagingAvailable?: boolean;
    remoteScanFailed?: boolean;
    remoteScanError?: string;
}): ServerStatus {
    return new ServerStatus({
        server: {
            up: opts.up ?? true,
            errorMessage: opts.up === false ? "Server is down" : ""
        },
        controller: {
            latestLocalScanTime: new Date(1000),
            // A non-null remote scan time keeps the "waiting for remote scan" notice out of the way
            latestRemoteScanTime: new Date(2000),
            latestRemoteScanFailed: opts.remoteScanFailed ?? false,
            latestRemoteScanError: opts.remoteScanError ?? "",
            safePublishAvailable: opts.safePublishAvailable ?? true,
            stagingAvailable: opts.stagingAvailable ?? true
        },
        storage: {
            localTotal: null,
            localUsed: null,
            remoteTotal: null,
            remoteUsed: null
        }
    });
}

function safePublishCalls(spy: jasmine.Spy): Notification[] {
    return spy.calls.allArgs()
        .map(args => args[0] as Notification)
        .filter(n => n.text === Localization.Notification.SAFE_PUBLISH_UNAVAILABLE);
}

function stagingCalls(spy: jasmine.Spy): Notification[] {
    return spy.calls.allArgs()
        .map(args => args[0] as Notification)
        .filter(n => n.text === Localization.Notification.STAGING_UNAVAILABLE);
}


describe("HeaderComponent", () => {
    let fixture: ComponentFixture<HeaderComponent>;
    let statusSubject: BehaviorSubject<ServerStatus>;
    let mockNotificationService: jasmine.SpyObj<NotificationService>;

    beforeEach(async () => {
        statusSubject = new BehaviorSubject<ServerStatus>(makeStatus({}));
        mockNotificationService = jasmine.createSpyObj("NotificationService", ["show", "hide"]);
        const mockLogger = jasmine.createSpyObj("LoggerService", ["debug", "info", "warn", "error"]);
        const mockRegistry = {
            serverStatusService: {status: statusSubject.asObservable()}
        };

        await TestBed.configureTestingModule({
            imports: [HeaderComponent],
            providers: [
                {provide: LoggerService, useValue: mockLogger},
                {provide: StreamServiceRegistry, useValue: mockRegistry},
                {provide: NotificationService, useValue: mockNotificationService}
            ]
        }).compileComponents();
    });

    function createComponent(): void {
        fixture = TestBed.createComponent(HeaderComponent);
        fixture.detectChanges();
    }

    afterEach(() => {
        fixture?.destroy();
    });

    describe("safe publication unavailable notice", () => {
        it("shows one non-dismissible DANGER notice with the generic text while unavailable", () => {
            statusSubject.next(makeStatus({safePublishAvailable: false}));
            createComponent();

            const shown = safePublishCalls(mockNotificationService.show);
            expect(shown.length).toBe(1);
            expect(shown[0].level).toBe(Notification.Level.DANGER);
            expect(shown[0].dismissible).toBe(false);
            expect(shown[0].text).toBe(Localization.Notification.SAFE_PUBLISH_UNAVAILABLE);
        });

        it("does not show the notice a second time for the same status", () => {
            statusSubject.next(makeStatus({safePublishAvailable: false}));
            createComponent();
            statusSubject.next(makeStatus({safePublishAvailable: false}));
            statusSubject.next(makeStatus({safePublishAvailable: false}));

            expect(safePublishCalls(mockNotificationService.show).length).toBe(1);
            expect(safePublishCalls(mockNotificationService.hide).length).toBe(0);
        });

        it("hides the same notice when safe publication becomes available again", () => {
            statusSubject.next(makeStatus({safePublishAvailable: false}));
            createComponent();
            const shown = safePublishCalls(mockNotificationService.show)[0];

            statusSubject.next(makeStatus({safePublishAvailable: true}));

            const hidden = safePublishCalls(mockNotificationService.hide);
            expect(hidden.length).toBe(1);
            expect(hidden[0]).toBe(shown);
        });

        it("hides the notice when the server goes down while unavailable", () => {
            statusSubject.next(makeStatus({safePublishAvailable: false}));
            createComponent();
            const shown = safePublishCalls(mockNotificationService.show)[0];

            statusSubject.next(makeStatus({up: false, safePublishAvailable: false}));

            const hidden = safePublishCalls(mockNotificationService.hide);
            expect(hidden.length).toBe(1);
            expect(hidden[0]).toBe(shown);
        });

        it("neither shows nor hides the notice when available from the start", () => {
            createComponent();
            statusSubject.next(makeStatus({safePublishAvailable: true}));

            expect(safePublishCalls(mockNotificationService.show).length).toBe(0);
            expect(safePublishCalls(mockNotificationService.hide).length).toBe(0);
        });

        it("does not show the notice while the server is down", () => {
            statusSubject.next(makeStatus({up: false, safePublishAvailable: false}));
            createComponent();

            expect(safePublishCalls(mockNotificationService.show).length).toBe(0);
        });
    });

    describe("staging folder unavailable notice", () => {
        it("shows one non-dismissible WARNING notice with the paused-transfers text while unavailable", () => {
            statusSubject.next(makeStatus({stagingAvailable: false}));
            createComponent();

            const shown = stagingCalls(mockNotificationService.show);
            expect(shown.length).toBe(1);
            expect(shown[0].level).toBe(Notification.Level.WARNING);
            expect(shown[0].dismissible).toBe(false);
            expect(shown[0].text).toBe(Localization.Notification.STAGING_UNAVAILABLE);
        });

        it("does not show the notice a second time for the same status", () => {
            statusSubject.next(makeStatus({stagingAvailable: false}));
            createComponent();
            statusSubject.next(makeStatus({stagingAvailable: false}));
            statusSubject.next(makeStatus({stagingAvailable: false}));

            expect(stagingCalls(mockNotificationService.show).length).toBe(1);
            expect(stagingCalls(mockNotificationService.hide).length).toBe(0);
        });

        it("hides the same notice when the staging folder is available again", () => {
            statusSubject.next(makeStatus({stagingAvailable: false}));
            createComponent();
            const shown = stagingCalls(mockNotificationService.show)[0];

            statusSubject.next(makeStatus({stagingAvailable: true}));

            const hidden = stagingCalls(mockNotificationService.hide);
            expect(hidden.length).toBe(1);
            expect(hidden[0]).toBe(shown);
        });

        it("hides the notice when the server goes down", () => {
            statusSubject.next(makeStatus({stagingAvailable: false}));
            createComponent();
            const shown = stagingCalls(mockNotificationService.show)[0];

            statusSubject.next(makeStatus({up: false, stagingAvailable: false}));

            const hidden = stagingCalls(mockNotificationService.hide);
            expect(hidden.length).toBe(1);
            expect(hidden[0]).toBe(shown);
        });

        it("neither shows nor hides the notice when available from the start", () => {
            createComponent();
            statusSubject.next(makeStatus({stagingAvailable: true}));

            expect(stagingCalls(mockNotificationService.show).length).toBe(0);
            expect(stagingCalls(mockNotificationService.hide).length).toBe(0);
        });

        it("does not show the notice while the server is down", () => {
            statusSubject.next(makeStatus({up: false, stagingAvailable: false}));
            createComponent();

            expect(stagingCalls(mockNotificationService.show).length).toBe(0);
        });

        it("shows it alongside the unsafe-move notice, each once and as separate notices", () => {
            statusSubject.next(makeStatus({safePublishAvailable: false, stagingAvailable: false}));
            createComponent();

            const staging = stagingCalls(mockNotificationService.show);
            const safePublish = safePublishCalls(mockNotificationService.show);
            expect(staging.length).toBe(1);
            expect(safePublish.length).toBe(1);
            expect(staging[0]).not.toBe(safePublish[0]);
        });
    });

    it("still shows the remote server error notice", () => {
        statusSubject.next(makeStatus({remoteScanFailed: true, remoteScanError: "timeout"}));
        createComponent();

        const remote = mockNotificationService.show.calls.allArgs()
            .map(args => args[0] as Notification)
            .filter(n => n.text === Localization.Notification.STATUS_REMOTE_SERVER_ERROR("timeout"));
        expect(remote.length).toBe(1);
        expect(remote[0].level).toBe(Notification.Level.WARNING);
    });
});
