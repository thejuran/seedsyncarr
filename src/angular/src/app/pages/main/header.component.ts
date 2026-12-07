import {Component, OnInit, OnDestroy} from "@angular/core";
import {Subject} from "rxjs";
import {takeUntil} from "rxjs/operators";

import {LoggerService} from "../../services/utils/logger.service";
import {ServerStatusService} from "../../services/server/server-status.service";
import {Notification} from "../../services/utils/notification";
import {NotificationService} from "../../services/utils/notification.service";
import {StreamServiceRegistry} from "../../services/base/stream-service.registry";
import {Localization} from "../../common/localization";

@Component({
    selector: "app-header",
    templateUrl: "./header.component.html",
    standalone: true,
    styleUrls: ["./header.component.scss"],
})

export class HeaderComponent implements OnInit, OnDestroy {
    private _serverStatusService: ServerStatusService;

    private _prevServerNotification: Notification | null;
    private _prevWaitingForRemoteScanNotification: Notification | null;
    private _prevRemoteServerErrorNotification: Notification | null = null;
    private _prevSafePublishNotification: Notification | null = null;
    private _prevStagingNotification: Notification | null = null;
    private destroy$ = new Subject<void>();

    constructor(private _logger: LoggerService,
                _streamServiceRegistry: StreamServiceRegistry,
                private _notificationService: NotificationService) {
        this._serverStatusService = _streamServiceRegistry.serverStatusService;
        this._prevServerNotification = null;
        this._prevWaitingForRemoteScanNotification = null;
    }

    ngOnInit(): void {
        // Set up a subscriber to show server status notifications
        this._serverStatusService.status.pipe(takeUntil(this.destroy$)).subscribe({
            next: status => {
                if (status.server.up) {
                    // Remove any server notifications we may have added
                    if (this._prevServerNotification != null) {
                        this._notificationService.hide(this._prevServerNotification);
                        this._prevServerNotification = null;
                    }
                } else {
                    // Create a notification
                    const notification = new Notification({
                        level: Notification.Level.DANGER,
                        text: status.server.errorMessage
                    });
                    // Show it, if different from the existing one
                    if (
                            this._prevServerNotification == null ||
                            this._prevServerNotification.text !== notification.text
                    ) {
                        // Hide existing, if any
                        if (this._prevServerNotification != null) {
                            this._notificationService.hide(this._prevServerNotification);
                        }
                        this._prevServerNotification = notification;
                        this._notificationService.show(this._prevServerNotification);
                        this._logger.debug("New server notification: %O", this._prevServerNotification);
                    }
                }
            }
        });

        // Set up a subscriber to show waiting for remote scan notification
        this._serverStatusService.status.pipe(takeUntil(this.destroy$)).subscribe({
            next: status => {
                if (status.server.up && status.controller.latestRemoteScanTime == null) {
                    // Server up and no remote scan - show notification if not already shown
                    if (this._prevWaitingForRemoteScanNotification == null) {
                        this._prevWaitingForRemoteScanNotification = new Notification({
                            level: Notification.Level.INFO,
                            text: Localization.Notification.STATUS_REMOTE_SCAN_WAITING
                        });
                        this._notificationService.show(this._prevWaitingForRemoteScanNotification);
                    }
                } else {
                    // Server down or remote scan available - hide notification if showing
                    if (this._prevWaitingForRemoteScanNotification != null) {
                        this._notificationService.hide(this._prevWaitingForRemoteScanNotification);
                        this._prevWaitingForRemoteScanNotification = null;
                    }
                }
            }
        });

        // Set up a subscriber to show remote server error notifications
        this._serverStatusService.status.pipe(takeUntil(this.destroy$)).subscribe({
            next: status => {
                if (status.server.up && status.controller.latestRemoteScanFailed === true) {
                    // Server up and remote scan failed - show notification if not already shown
                    const level = Notification.Level.WARNING;
                    const text = Localization.Notification.STATUS_REMOTE_SERVER_ERROR(status.controller.latestRemoteScanError);
                    if (this._prevRemoteServerErrorNotification != null
                           && this._prevRemoteServerErrorNotification.text !== text) {
                        // Text changed, hide old notification
                        this._notificationService.hide(this._prevRemoteServerErrorNotification);
                        this._prevRemoteServerErrorNotification = null;
                    }
                    if (this._prevRemoteServerErrorNotification == null) {
                        this._prevRemoteServerErrorNotification = new Notification(({
                            level: level,
                            text: text
                        }));
                        this._notificationService.show(this._prevRemoteServerErrorNotification);
                    }
                } else {
                    // Server down or error is gone - hide notification if showing
                    if (this._prevRemoteServerErrorNotification != null) {
                        this._notificationService.hide(this._prevRemoteServerErrorNotification);
                        this._prevRemoteServerErrorNotification = null;
                    }
                }
            }
        });

        // Set up a subscriber to show the safe-publication-unavailable notice
        this._serverStatusService.status.pipe(takeUntil(this.destroy$)).subscribe({
            next: status => {
                if (status.server.up && status.controller.safePublishAvailable === false) {
                    // Server up and safe publication unavailable - show notice if not already shown
                    if (this._prevSafePublishNotification == null) {
                        this._prevSafePublishNotification = new Notification({
                            level: Notification.Level.DANGER,
                            text: Localization.Notification.SAFE_PUBLISH_UNAVAILABLE,
                            dismissible: false
                        });
                        this._notificationService.show(this._prevSafePublishNotification);
                    }
                } else {
                    // Server down or safe publication available again - hide notice if showing
                    if (this._prevSafePublishNotification != null) {
                        this._notificationService.hide(this._prevSafePublishNotification);
                        this._prevSafePublishNotification = null;
                    }
                }
            }
        });

        // Set up a subscriber to show the paused-transfers notice for a missing staging folder
        this._serverStatusService.status.pipe(takeUntil(this.destroy$)).subscribe({
            next: status => {
                if (status.server.up && status.controller.stagingAvailable === false) {
                    // Server up and staging folder unavailable - show notice if not already shown
                    if (this._prevStagingNotification == null) {
                        this._prevStagingNotification = new Notification({
                            level: Notification.Level.WARNING,
                            text: Localization.Notification.STAGING_UNAVAILABLE,
                            dismissible: false
                        });
                        this._notificationService.show(this._prevStagingNotification);
                    }
                } else {
                    // Server down or staging folder available again - hide notice if showing
                    if (this._prevStagingNotification != null) {
                        this._notificationService.hide(this._prevStagingNotification);
                        this._prevStagingNotification = null;
                    }
                }
            }
        });
    }

    ngOnDestroy(): void {
        this.destroy$.next();
        this.destroy$.complete();
    }
}
