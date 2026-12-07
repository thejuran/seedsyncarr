import {ComponentFixture, TestBed} from "@angular/core/testing";

import {TransferRowComponent} from "../../../../pages/files/transfer-row.component";
import {ViewFile} from "../../../../services/files/view-file";
import {FileSelectionService} from "../../../../services/files/file-selection.service";
import {Localization} from "../../../../common/localization";


// Simplified template for unit testing — mirrors key structural elements
const TEST_TEMPLATE = `
<td class="cell-checkbox" appClickStopPropagation>
  <input type="checkbox" class="ss-checkbox"
         [checked]="isSelected()"
         (click)="onCheckboxClick($event)"
         [attr.aria-label]="'Select ' + file.name" />
</td>
<td class="cell-name">{{ file.name }}</td>
<td class="cell-status"><span [class]="badgeClass">{{ badgeLabel }}</span></td>
<td class="cell-progress">
  @if (file.percentDownloaded != null && file.percentDownloaded < 100) {
    <div class="progress-wrap">
      <div class="progress-bar progress-bar-striped progress-bar-animated"
           [class.bg-warning]="isDownloading"
           [style.width.%]="file.percentDownloaded"></div>
      <span class="progress-pct">{{ file.percentDownloaded }}%</span>
    </div>
  }
</td>
<td class="cell-speed">
  @if (isDownloading && file.downloadingSpeed) {
    {{ file.downloadingSpeed }}
  }
</td>
<td class="cell-eta">
  @if (isDownloading && file.eta) {
    {{ file.eta }}
  }
</td>
<td class="cell-size">{{ file.remoteSize }}</td>
`;


describe("TransferRowComponent", () => {
    let component: TransferRowComponent;
    let fixture: ComponentFixture<TransferRowComponent>;
    let selectionService: FileSelectionService;

    beforeEach(async () => {
        await TestBed.configureTestingModule({
            imports: [TransferRowComponent]
        })
        .overrideTemplate(TransferRowComponent, TEST_TEMPLATE)
        .compileComponents();

        fixture = TestBed.createComponent(TransferRowComponent);
        component = fixture.componentInstance;
        selectionService = TestBed.inject(FileSelectionService);
        selectionService.clearSelection();
    });

    function setFile(status: ViewFile.Status, opts: Partial<ViewFile> = {}): void {
        component.file = new ViewFile({
            name: "test-file.mkv",
            status,
            remoteSize: 5000,
            localSize: 2500,
            percentDownloaded: 50,
            downloadingSpeed: 1000,
            eta: 120,
            ...opts
        });
        fixture.detectChanges();
    }

    it("should create", () => {
        setFile(ViewFile.Status.DEFAULT);
        expect(component).toBeDefined();
    });

    // DASH-08: Badge labels
    it("should return 'Syncing' badge for DOWNLOADING status", () => {
        setFile(ViewFile.Status.DOWNLOADING);
        expect(component.badgeLabel).toBe("Syncing");
    });

    it("should return 'Queued' badge for QUEUED status", () => {
        setFile(ViewFile.Status.QUEUED);
        expect(component.badgeLabel).toBe("Queued");
    });

    it("should return 'Synced' badge for DOWNLOADED status", () => {
        setFile(ViewFile.Status.DOWNLOADED);
        expect(component.badgeLabel).toBe("Synced");
    });

    it("should return 'Failed' badge for STOPPED status", () => {
        setFile(ViewFile.Status.STOPPED);
        expect(component.badgeLabel).toBe("Failed");
    });

    it("should return 'Deleted' badge for DELETED status", () => {
        setFile(ViewFile.Status.DELETED);
        expect(component.badgeLabel).toBe("Deleted");
    });

    // Incident 2026-07-23: a DELETED file that still exists remotely with no
    // local content is being skipped by auto-queue — it must be visually
    // distinct from a plain deleted file so silent skips are noticeable.
    it("should return 'Skipped (remote)' badge for DELETED with remote content and no local content", () => {
        setFile(ViewFile.Status.DELETED, {remoteSize: 5000, localSize: null});
        expect(component.badgeLabel).toBe("Skipped (remote)");
        expect(component.badgeClass).toContain("bg-warning");
    });

    it("should return 'Skipped (remote)' badge for DELETED with remote content and zero local size", () => {
        setFile(ViewFile.Status.DELETED, {remoteSize: 5000, localSize: 0});
        expect(component.badgeLabel).toBe("Skipped (remote)");
    });

    it("should return plain 'Deleted' badge for DELETED with no remote content", () => {
        setFile(ViewFile.Status.DELETED, {remoteSize: null, localSize: null});
        expect(component.badgeLabel).toBe("Deleted");
        expect(component.badgeClass).toContain("bg-danger");
    });

    it("should return plain 'Deleted' badge for DELETED with local content still present", () => {
        setFile(ViewFile.Status.DELETED, {remoteSize: 5000, localSize: 2500});
        expect(component.badgeLabel).toBe("Deleted");
    });

    // A DEFAULT file the completion gate is holding shows as "Waiting" with
    // the reason, instead of the plain dash.
    describe("held (Waiting) state", () => {
        const LABELS: [string, string][] = [
            ["sonarr_unavailable", "Sonarr unavailable"],
            ["radarr_unavailable", "Radarr unavailable"],
            ["ambiguous_match", "Ambiguous match"],
            ["still_downloading", "Still downloading"],
            ["no_queue_entry", "No matching queue entry"],
        ];

        it("shows 'Waiting' with a secondary badge for DEFAULT with a hold reason", () => {
            setFile(ViewFile.Status.DEFAULT, {holdReason: "still_downloading"});
            expect(component.isWaiting).toBe(true);
            expect(component.badgeLabel).toBe("Waiting");
            expect(component.badgeClass).toBe("badge bg-secondary");
            expect(component.holdReasonLabel).toBe("Still downloading");
        });

        it("keeps the plain dash for DEFAULT without a hold reason", () => {
            setFile(ViewFile.Status.DEFAULT, {holdReason: null});
            expect(component.isWaiting).toBe(false);
            expect(component.badgeLabel).toBe("\u2014");
            expect(component.badgeClass).toBe("badge bg-dark");
        });

        it("ignores a stale hold reason outside DEFAULT", () => {
            setFile(ViewFile.Status.DOWNLOADING, {holdReason: "still_downloading"});
            expect(component.isWaiting).toBe(false);
            expect(component.badgeLabel).toBe("Syncing");
        });

        LABELS.forEach(([code, label]) => {
            it(`maps hold reason '${code}' to '${label}'`, () => {
                setFile(ViewFile.Status.DEFAULT, {holdReason: code});
                expect(component.holdReasonLabel).toBe(label);
            });
        });

        it("is not Waiting for a Held row", () => {
            setFile(ViewFile.Status.HELD, {stagedReason: "collision"});
            expect(component.isWaiting).toBe(false);
            expect(component.isHeldState).toBe(true);
        });

        it("is not Held for a Waiting row", () => {
            setFile(ViewFile.Status.DEFAULT, {holdReason: "still_downloading"});
            expect(component.isHeldState).toBe(false);
        });

        it("shows an unknown hold code as the code itself", () => {
            setFile(ViewFile.Status.DEFAULT, {holdReason: "some_new_reason"});
            expect(component.holdReasonLabel).toBe("some_new_reason");
            expect(component.badgeLabel).toBe("Waiting");
        });
    });

    // DASH-08: Badge CSS classes with semantic colors
    it("should return warning badge class for DOWNLOADING", () => {
        setFile(ViewFile.Status.DOWNLOADING);
        expect(component.badgeClass).toContain("bg-warning");
    });

    it("should return success badge class for DOWNLOADED", () => {
        setFile(ViewFile.Status.DOWNLOADED);
        expect(component.badgeClass).toContain("bg-success");
    });

    it("should return danger badge class for STOPPED", () => {
        setFile(ViewFile.Status.STOPPED);
        expect(component.badgeClass).toContain("bg-danger");
    });

    it("should return secondary badge class for QUEUED", () => {
        setFile(ViewFile.Status.QUEUED);
        expect(component.badgeClass).toContain("bg-secondary");
    });

    // DASH-09: isDownloading getter
    it("should report isDownloading true for DOWNLOADING status", () => {
        setFile(ViewFile.Status.DOWNLOADING);
        expect(component.isDownloading).toBe(true);
    });

    it("should report isDownloading false for non-DOWNLOADING status", () => {
        setFile(ViewFile.Status.DOWNLOADED);
        expect(component.isDownloading).toBe(false);
    });

    // DASH-09: Progress bar rendering
    it("should render progress bar for downloading file", () => {
        setFile(ViewFile.Status.DOWNLOADING, {percentDownloaded: 45});
        const bar = fixture.nativeElement.querySelector(".progress-bar");
        expect(bar).toBeTruthy();
        const pct = fixture.nativeElement.querySelector(".progress-pct");
        expect(pct!.textContent).toContain("45");
    });

    // DASH-10: Speed and ETA rendering
    it("should render speed for downloading file", () => {
        setFile(ViewFile.Status.DOWNLOADING, {downloadingSpeed: 5000});
        const speed = fixture.nativeElement.querySelector(".cell-speed");
        expect(speed!.textContent!.trim()).toContain("5000");
    });

    it("should render ETA for downloading file", () => {
        setFile(ViewFile.Status.DOWNLOADING, {eta: 300});
        const eta = fixture.nativeElement.querySelector(".cell-eta");
        expect(eta!.textContent!.trim()).toContain("300");
    });

    it("should not render speed for non-downloading file", () => {
        setFile(ViewFile.Status.DOWNLOADED, {downloadingSpeed: 0});
        const speed = fixture.nativeElement.querySelector(".cell-speed");
        expect(speed!.textContent!.trim()).toBe("");
    });

    // DASH-10: Size column
    it("should render file size", () => {
        setFile(ViewFile.Status.DOWNLOADED, {remoteSize: 9999});
        const size = fixture.nativeElement.querySelector(".cell-size");
        expect(size!.textContent).toContain("9999");
    });

    describe("checkbox + selection signal", () => {
        it("reflects isSelected() = false when the service selection does not contain the file name", () => {
            setFile(ViewFile.Status.DEFAULT, {name: "alpha.mkv"});
            selectionService.clearSelection();
            fixture.detectChanges();

            expect(component.isSelected()).toBe(false);
            const checkbox = fixture.nativeElement.querySelector("input.ss-checkbox") as HTMLInputElement;
            expect(checkbox.checked).toBe(false);
            expect(fixture.debugElement.nativeElement.classList.contains("row-selected")).toBe(false);
        });

        it("reflects isSelected() = true + applies row-selected class when service selection contains the file name", () => {
            setFile(ViewFile.Status.DEFAULT, {name: "beta.mkv"});
            selectionService.select("beta.mkv");
            fixture.detectChanges();

            expect(component.isSelected()).toBe(true);
            const checkbox = fixture.nativeElement.querySelector("input.ss-checkbox") as HTMLInputElement;
            expect(checkbox.checked).toBe(true);
            expect(fixture.debugElement.nativeElement.classList.contains("row-selected")).toBe(true);
        });

        it("emits checkboxToggle with shiftKey=false on plain click", () => {
            setFile(ViewFile.Status.DEFAULT, {name: "gamma.mkv"});
            let emission: {file: ViewFile, shiftKey: boolean} | null = null;
            const sub = component.checkboxToggle.subscribe(e => emission = e);

            component.onCheckboxClick(new MouseEvent("click", {shiftKey: false}));

            expect(emission).not.toBeNull();
            expect(emission!.file).toBe(component.file);
            expect(emission!.shiftKey).toBe(false);
            sub.unsubscribe();
        });

        it("emits checkboxToggle with shiftKey=true on shift+click", () => {
            setFile(ViewFile.Status.DEFAULT, {name: "delta.mkv"});
            let emission: {file: ViewFile, shiftKey: boolean} | null = null;
            const sub = component.checkboxToggle.subscribe(e => emission = e);

            component.onCheckboxClick(new MouseEvent("click", {shiftKey: true}));

            expect(emission).not.toBeNull();
            expect(emission!.shiftKey).toBe(true);
            sub.unsubscribe();
        });

        it("host aria-label includes 'selected' suffix when selected", () => {
            setFile(ViewFile.Status.DEFAULT, {name: "epsilon.mkv"});
            selectionService.select("epsilon.mkv");
            fixture.detectChanges();

            const selectedLabel = fixture.debugElement.nativeElement.getAttribute("aria-label") as string;
            expect(selectedLabel.endsWith(", selected")).toBe(true);

            selectionService.clearSelection();
            fixture.detectChanges();

            const unselectedLabel = fixture.debugElement.nativeElement.getAttribute("aria-label") as string;
            expect(unselectedLabel.endsWith(", selected")).toBe(false);
        });
    });
});

// Renders the production template so the hold reason markup is covered.
describe("TransferRowComponent (production template)", () => {
    let component: TransferRowComponent;
    let fixture: ComponentFixture<TransferRowComponent>;

    beforeEach(async () => {
        await TestBed.configureTestingModule({
            imports: [TransferRowComponent]
        }).compileComponents();

        fixture = TestBed.createComponent(TransferRowComponent);
        component = fixture.componentInstance;
    });

    function setFile(status: ViewFile.Status, opts: Partial<ViewFile> = {}): void {
        component.file = new ViewFile({
            name: "held.mkv",
            fullPath: "/held.mkv",
            status,
            remoteSize: 5000,
            ...opts
        });
        fixture.detectChanges();
    }

    it("renders the hold reason in the file meta line and as the badge title", () => {
        setFile(ViewFile.Status.DEFAULT, {holdReason: "still_downloading"});
        const el: HTMLElement = fixture.nativeElement;

        const meta = el.querySelector(".file-meta")!;
        expect(meta.textContent).toContain("Still downloading");
        expect(el.querySelector(".hold-reason")!.textContent!.trim()).toBe("Still downloading");

        const badge = el.querySelector(".status-badge")!;
        expect(badge.textContent!.trim()).toBe("Waiting");
        expect(badge.getAttribute("title")).toBe("Still downloading");
    });

    it("renders no hold reason or badge title for an unheld file", () => {
        setFile(ViewFile.Status.DEFAULT, {holdReason: null});
        const el: HTMLElement = fixture.nativeElement;

        expect(el.querySelector(".hold-reason")).toBeNull();
        expect(el.querySelector(".status-badge")!.hasAttribute("title")).toBe(false);
    });
});

// A finished or stopped transfer that was not moved into the downloads folder.
describe("TransferRowComponent Held state (production template)", () => {
    const REASONS = ["collision", "source_gone", "publish_failed", "staged_invalid",
        "safe_publish_unavailable", "unverified"];

    function render(status: ViewFile.Status, opts: Partial<ViewFile> = {}): ComponentFixture<TransferRowComponent> {
        const fixture = TestBed.createComponent(TransferRowComponent);
        fixture.componentInstance.file = new ViewFile({
            name: "Pack",
            fullPath: "/Pack",
            status,
            remoteSize: 5000,
            localSize: 5000,
            percentDownloaded: 100,
            downloadingSpeed: 0,
            eta: 0,
            ...opts
        });
        fixture.detectChanges();
        return fixture;
    }

    beforeEach(async () => {
        await TestBed.configureTestingModule({
            imports: [TransferRowComponent]
        }).compileComponents();
    });

    it("shows a Held badge with the warning class and no icon", () => {
        const fixture = render(ViewFile.Status.HELD, {stagedReason: "collision"});
        const badge: HTMLElement = fixture.nativeElement.querySelector(".status-badge");
        expect(badge.textContent!.trim()).toBe("Held");
        expect(fixture.componentInstance.badgeClass).toBe("badge bg-warning text-dark");
        expect(badge.className).toBe("status-badge badge bg-warning text-dark");
        expect(badge.querySelector("i")).toBeNull();
    });

    REASONS.forEach(code => {
        it(`shows the '${code}' reason as the badge title and inline`, () => {
            const fixture = render(ViewFile.Status.HELD, {stagedReason: code});
            const el: HTMLElement = fixture.nativeElement;
            const label = Localization.Held.label(code);
            expect(el.querySelector(".status-badge")!.getAttribute("title")).toBe(label);
            expect(el.querySelector(".held-reason")!.textContent!.trim()).toBe(label);
        });
    });

    it("shows the staged size after the reason", () => {
        const fixture = render(ViewFile.Status.HELD, {stagedReason: "collision", stagedSize: 1514000000});
        const el: HTMLElement = fixture.nativeElement;
        const staged = el.querySelector(".staged-size")!;
        expect(staged.textContent!.trim()).toBe("Staged 1.41 GB");
        expect(staged.previousElementSibling!.classList.contains("file-meta-dot")).toBe(true);
    });

    it("shows no staged segment when nothing is staged", () => {
        for (const size of [null, 0]) {
            const fixture = render(ViewFile.Status.HELD, {stagedReason: "unverified", stagedSize: size});
            expect(fixture.nativeElement.querySelector(".staged-size")).toBeNull();
        }
    });

    it("orders the meta line path, size, reason, staged size", () => {
        const fixture = render(ViewFile.Status.HELD, {stagedReason: "source_gone", stagedSize: 4000});
        const meta: HTMLElement = fixture.nativeElement.querySelector(".file-meta");
        const classes = Array.from(meta.children).map(c => c.className);
        expect(classes).toEqual(["file-path", "file-meta-dot", "", "file-meta-dot", "held-reason",
            "file-meta-dot", "staged-size"]);
    });

    it("shows no progress bar, speed or ETA, never Done", () => {
        const fixture = render(ViewFile.Status.HELD, {stagedReason: "collision", percentDownloaded: 100});
        const el: HTMLElement = fixture.nativeElement;
        const progress = el.querySelector(".cell-progress")!;
        expect(progress.querySelector(".progress-track")).toBeNull();
        expect(progress.querySelector("span.text-muted-soft")).not.toBeNull();
        expect(el.querySelector(".cell-speed")!.textContent!.trim()).toBe("-");
        expect(el.querySelector(".cell-eta")!.textContent!.trim()).toBe("-");
        expect(el.querySelector(".cell-eta")!.textContent).not.toContain("Done");
    });

    it("labels the host for assistive technology", () => {
        const fixture = render(ViewFile.Status.HELD, {stagedReason: "collision"});
        expect(fixture.nativeElement.getAttribute("aria-label")).toBe("Pack, held");
    });

    it("renders Failed and Pending rows with staged data exactly as without", () => {
        for (const status of [ViewFile.Status.STOPPED, ViewFile.Status.DEFAULT]) {
            const opts = {localSize: 2000, percentDownloaded: 40};
            const plain = render(status, opts).nativeElement.innerHTML;
            const staged = render(status, {...opts, stagedSize: 2000, hasStagedCopy: true}).nativeElement.innerHTML;
            expect(staged).toBe(plain);
        }
    });
});

// Sizes and speed are shown with three significant digits (13.3 GB, not 10 GB).
describe("TransferRowComponent sizes and speed (production template)", () => {
    function render(status: ViewFile.Status, opts: Partial<ViewFile> = {}): ComponentFixture<TransferRowComponent> {
        const fixture = TestBed.createComponent(TransferRowComponent);
        fixture.componentInstance.file = new ViewFile({
            name: "Pack",
            fullPath: "/Pack",
            status,
            remoteSize: 5000,
            localSize: 5000,
            percentDownloaded: 100,
            downloadingSpeed: 0,
            eta: 0,
            ...opts
        });
        fixture.detectChanges();
        return fixture;
    }

    beforeEach(async () => {
        await TestBed.configureTestingModule({
            imports: [TransferRowComponent]
        }).compileComponents();
    });

    it("shows the size with three significant digits in the Size cell and in the meta line", () => {
        const fixture = render(ViewFile.Status.DEFAULT, {remoteSize: 14231064617});
        const el: HTMLElement = fixture.nativeElement;
        expect(el.querySelector("td.cell-size")!.textContent!.trim()).toBe("13.3 GB");
        expect(el.querySelector(".file-meta")!.textContent).toContain("13.3 GB");
    });

    it("shows the downloaded size and the speed with three significant digits", () => {
        const fixture = render(ViewFile.Status.DOWNLOADING, {
            localSize: 548405248,
            percentDownloaded: 4,
            downloadingSpeed: 5000
        });
        const el: HTMLElement = fixture.nativeElement;
        expect(el.querySelector(".progress-labels span")!.textContent!.trim()).toBe("523 MB");
        expect(el.querySelector(".speed-value")!.textContent!.trim()).toBe("4.88 KB/s");
    });
});
