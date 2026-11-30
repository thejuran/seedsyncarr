import {fakeAsync, TestBed, tick} from "@angular/core/testing";

import * as Immutable from "immutable";

import {ViewFileComparator, ViewFileService} from "../../../../services/files/view-file.service";
import {LoggerService} from "../../../../services/utils/logger.service";
import {StreamServiceRegistry} from "../../../../services/base/stream-service.registry";
import {MockStreamServiceRegistry} from "../../../mocks/mock-stream-service.registry";
import {ConnectedService} from "../../../../services/utils/connected.service";
import {MockModelFileService} from "../../../mocks/mock-model-file.service";
import {ModelFile} from "../../../../services/files/model-file";
import {ViewFile} from "../../../../services/files/view-file";
import {ViewFileFilterCriteria} from "../../../../services/files/view-file.service";
import {FileSelectionService} from "../../../../services/files/file-selection.service";

// Type for test vectors: [[ModelFile.State, localSize, remoteSize], [expectedResult, ViewFile.Status]]
type TestVector = [[ModelFile.State, number | null | undefined, number | null | undefined], [boolean, ViewFile.Status]];


describe("Testing view file service", () => {
    let viewService: ViewFileService;
    let mockModelService: MockModelFileService;
    let fileSelectionService: FileSelectionService;

    beforeEach(() => {
        TestBed.configureTestingModule({
            providers: [
                ViewFileService,
                LoggerService,
                ConnectedService,
                FileSelectionService,
                {provide: StreamServiceRegistry, useClass: MockStreamServiceRegistry}
            ]
        });

        viewService = TestBed.inject(ViewFileService);
        fileSelectionService = TestBed.inject(FileSelectionService);
        const mockRegistry: MockStreamServiceRegistry = TestBed.inject(StreamServiceRegistry) as unknown as MockStreamServiceRegistry;
        mockModelService = mockRegistry.modelFileService;
    });

    it("should create an instance", () => {
        expect(viewService).toBeDefined();
    });

    it("should forward an empty model by default", fakeAsync(() => {
        let count = 0;

        const sub = viewService.files.subscribe({
            next: list => {
                expect(list.size).toBe(0);
                count++;
            }
        });

        tick();
        expect(count).toBe(1);
        sub.unsubscribe();
    }));

    it("should forward an empty model", fakeAsync(() => {
        const model = Immutable.Map<string, ModelFile>();
        mockModelService._files.next(model);
        tick();

        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                expect(list.size).toBe(0);
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        sub.unsubscribe();
    }));

    it("should survive an exception during view build and keep processing model updates", fakeAsync(() => {
        // Incident 2026-07-23: a throw inside the model subscription's next()
        // handler killed the subscription permanently and silently — the file
        // list froze (rendered 0 files) while the backend kept streaming.
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const svc: any = viewService;
        const original = svc.buildViewFromModelFiles.bind(svc);
        let shouldThrow = true;
        spyOn(svc, "buildViewFromModelFiles").and.callFake((modelFiles: Immutable.Map<string, ModelFile>) => {
            if (shouldThrow) {
                shouldThrow = false;
                throw new Error("simulated internal desync");
            }
            return original(modelFiles);
        });

        let model = Immutable.Map<string, ModelFile>();
        model = model.set("a", new ModelFile({name: "a", is_dir: false, state: ModelFile.State.DEFAULT}));
        // First emission throws inside the handler -> recovery path rebuilds
        mockModelService._files.next(model);
        tick();

        let latest: Immutable.List<ViewFile> = null!;
        const sub = viewService.files.subscribe(list => latest = list);
        tick();
        expect(latest.size).toBe(1);
        expect(latest.get(0)!.name).toBe("a");

        // Subscription must still be alive: subsequent emissions processed
        model = model.set("b", new ModelFile({name: "b", is_dir: false, state: ModelFile.State.DEFAULT}));
        mockModelService._files.next(model);
        tick();
        expect(latest.size).toBe(2);
        sub.unsubscribe();
    }));

    it("should correctly populate ViewFile props from a ModelFile", fakeAsync(() => {
        let model = Immutable.Map<string, ModelFile>();
        model = model.set("a", new ModelFile({
            name: "a",
            is_dir: true,
            local_size: 0,
            remote_size: 11,
            state: ModelFile.State.DEFAULT,
            downloading_speed: 111,
            eta: 1111,
            full_path: "root/a",
            is_extractable: true,
            local_created_timestamp: new Date("November 9, 2018 21:40:18"),
            local_modified_timestamp: new Date(1541828418943),
            remote_created_timestamp: null as unknown as Date,
            remote_modified_timestamp: new Date(1541828418943),
        }));
        mockModelService._files.next(model);
        tick();

        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                expect(list.size).toBe(1);
                const file = list.get(0)!;
                expect(file!.name).toBe("a");
                expect(file!.isDir).toBe(true);
                expect(file!.localSize).toBe(0);
                expect(file!.remoteSize).toBe(11);
                expect(file!.status).toBe(ViewFile.Status.DEFAULT);
                expect(file!.downloadingSpeed).toBe(111);
                expect(file!.eta).toBe(1111);
                expect(file!.fullPath).toBe("root/a");
                expect(file!.isArchive).toBe(true);
                expect(file!.localCreatedTimestamp).toEqual(new Date("November 9, 2018 21:40:18"));
                expect(file!.localModifiedTimestamp).toEqual(new Date(1541828418943));
                expect(file!.remoteCreatedTimestamp).toBeNull();
                expect(file!.remoteModifiedTimestamp).toEqual(new Date(1541828418943));
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        sub.unsubscribe();
    }));

    it("should correctly set the ViewFile status", fakeAsync(() => {
        let modelFile = new ModelFile({
            name: "a",
            state: ModelFile.State.DEFAULT,
        });
        let model = Immutable.Map<string, ModelFile>();
        model = model.set(modelFile.name, modelFile);

        const expectedStates = [
            ViewFile.Status.DEFAULT,
            ViewFile.Status.QUEUED,
            ViewFile.Status.DOWNLOADING,
            ViewFile.Status.DOWNLOADED,
            ViewFile.Status.STOPPED,
            ViewFile.Status.DELETED,
            ViewFile.Status.EXTRACTING,
            ViewFile.Status.EXTRACTED
        ];

        // First state - DEFAULT
        mockModelService._files.next(model);
        tick();

        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                expect(list.size).toBe(1);
                const file = list.get(0)!;
                expect(file!.status).toBe(expectedStates[count++]);
            }
        });
        tick();
        expect(count).toBe(1);

        // Next state - QUEUED
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.QUEUED));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(2);

        // Next state - DOWNLOADING
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.DOWNLOADING));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(3);

        // Next state - DOWNLOADED
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.DOWNLOADED));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(4);

        // Next state - STOPPED
        // local size and remote size > 0
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.DEFAULT));
        modelFile = new ModelFile(modelFile.set("local_size", 50));
        modelFile = new ModelFile(modelFile.set("remote_size", 50));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(5);

        // Next state - DELETED
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.DELETED));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(6);

        // Next state - EXTRACTING
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.EXTRACTING));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(7);

        // Next state - EXTRACTED
        modelFile = new ModelFile(modelFile.set("state", ModelFile.State.EXTRACTED));
        model = model.set(modelFile.name, modelFile);
        mockModelService._files.next(model);
        tick();
        expect(count).toBe(8);
        sub.unsubscribe();
    }));

    it("should always set a non-null file sizes in ViewFile", fakeAsync(() => {
        let model = Immutable.Map<string, ModelFile>();
        model = model.set("a", new ModelFile({
            name: "a",
            local_size: null as unknown as number,
            remote_size: null as unknown as number,
        }));
        mockModelService._files.next(model);
        tick();

        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                expect(list.size).toBe(1);
                const file = list.get(0)!;
                expect(file!.localSize).toBe(0);
                expect(file!.remoteSize).toBe(0);
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        sub.unsubscribe();
    }));

    it("should correctly set ViewFile percent downloaded", fakeAsync(() => {
        // Test vectors of local size, remote size, percentage
        const testVectors = [
            [0, 10, 0],
            [5, 10, 50],
            [10, 10, 100],
            [null as unknown as number, 10, 0],
            [10, null as unknown as number, 100],
            // Extracted files: local (unpacked) > remote (archive) clamps at 100, not 199%
            [20, 10, 100],
            [100, 50, 100]
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    expect(file!.percentDownloaded).toBe(testVectors[count][2]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                local_size: vector[0],
                remote_size: vector[1],
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    it("should should correctly set ViewFile isQueueable", fakeAsync(() => {
        // Test and expected result vectors
        // test - [ModelFile.State, local size, remote size]
        // result - [isQueueable, ViewFile.Status]
        const testVectors: TestVector[] = [
            // Default remote file is queueable
            [[ModelFile.State.DEFAULT, null as unknown as number, 100], [true, ViewFile.Status.DEFAULT]],
            // Default local file is NOT queueable
            [[ModelFile.State.DEFAULT, 100, null as unknown as number], [false, ViewFile.Status.DEFAULT]],
            // Stopped file is queueable
            [[ModelFile.State.DEFAULT, 50, 100], [true, ViewFile.Status.STOPPED]],
            // Deleted file is queueable
            [[ModelFile.State.DELETED, null as unknown as number, 100], [true, ViewFile.Status.DELETED]],
            // Queued file is NOT queueable
            [[ModelFile.State.QUEUED, null as unknown as number, 100], [false, ViewFile.Status.QUEUED]],
            // Downloading file is NOT queueable
            [[ModelFile.State.DOWNLOADING, 10, 100], [false, ViewFile.Status.DOWNLOADING]],
            // Downloaded file is NOT queueable
            [[ModelFile.State.DOWNLOADED, 100, 100], [false, ViewFile.Status.DOWNLOADED]],
            // Extracting file is NOT queueable
            [[ModelFile.State.EXTRACTING, 100, 100], [false, ViewFile.Status.EXTRACTING]],
            // Extracting local-only file is NOT queueable
            [[ModelFile.State.EXTRACTING, 100, null as unknown as number], [false, ViewFile.Status.EXTRACTING]],
            // Extracted file is NOT queueable
            [[ModelFile.State.EXTRACTED, 100, 100], [false, ViewFile.Status.EXTRACTED]],
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    const resultVector = testVectors[count][1];
                    expect(file!.isQueueable).toBe(resultVector[0]);
                    expect(file!.status).toBe(resultVector[1]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            const testVector = vector[0];
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                state: testVector[0],
                local_size: testVector[1] ?? undefined,
                remote_size: testVector[2] ?? undefined,
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    it("should should correctly set ViewFile isStoppable", fakeAsync(() => {
        // Test and expected result vectors
        // test - [ModelFile.State, local size, remote size]
        // result - [isStoppable, ViewFile.Status]
        const testVectors: TestVector[] = [
            // Default remote file is NOT stoppable
            [[ModelFile.State.DEFAULT, null as unknown as number, 100], [false, ViewFile.Status.DEFAULT]],
            // Default local file is NOT stoppable
            [[ModelFile.State.DEFAULT, 100, null as unknown as number], [false, ViewFile.Status.DEFAULT]],
            // Stopped file is NOT stoppable
            [[ModelFile.State.DEFAULT, 50, 100], [false, ViewFile.Status.STOPPED]],
            // Deleted file is NOT stoppable
            [[ModelFile.State.DELETED, null as unknown as number, 100], [false, ViewFile.Status.DELETED]],
            // Queued file is stoppable
            [[ModelFile.State.QUEUED, null as unknown as number, 100], [true, ViewFile.Status.QUEUED]],
            // Downloading file is stoppable
            [[ModelFile.State.DOWNLOADING, 10, 100], [true, ViewFile.Status.DOWNLOADING]],
            // Downloaded file is NOT stoppable
            [[ModelFile.State.DOWNLOADED, 100, 100], [false, ViewFile.Status.DOWNLOADED]],
            // Extracting file is NOT stoppable
            [[ModelFile.State.EXTRACTING, 100, 100], [false, ViewFile.Status.EXTRACTING]],
            // Extracted file is NOT stoppable
            [[ModelFile.State.EXTRACTED, 100, 100], [false, ViewFile.Status.EXTRACTED]],
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    const resultVector = testVectors[count][1];
                    expect(file!.isStoppable).toBe(resultVector[0]);
                    expect(file!.status).toBe(resultVector[1]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            const testVector = vector[0];
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                state: testVector[0],
                local_size: testVector[1] ?? undefined,
                remote_size: testVector[2] ?? undefined,
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    it("should should correctly set ViewFile isExtractable", fakeAsync(() => {
        // Test and expected result vectors
        // test - [ModelFile.State, local size, remote size]
        // result - [isExtractable, ViewFile.Status]
        const testVectors: TestVector[] = [
            // Default remote file is NOT extractable
            [[ModelFile.State.DEFAULT, null as unknown as number, 100], [false, ViewFile.Status.DEFAULT]],
            // Default local file is extractable
            [[ModelFile.State.DEFAULT, 100, null as unknown as number], [true, ViewFile.Status.DEFAULT]],
            // Stopped file is extractable
            [[ModelFile.State.DEFAULT, 50, 100], [true, ViewFile.Status.STOPPED]],
            // Deleted file is NOT extractable
            [[ModelFile.State.DELETED, null as unknown as number, 100], [false, ViewFile.Status.DELETED]],
            // Queued file is NOT extractable
            [[ModelFile.State.QUEUED, null as unknown as number, 100], [false, ViewFile.Status.QUEUED]],
            // Downloading file is NOT extractable
            [[ModelFile.State.DOWNLOADING, 10, 100], [false, ViewFile.Status.DOWNLOADING]],
            // Downloaded file is extractable
            [[ModelFile.State.DOWNLOADED, 100, 100], [true, ViewFile.Status.DOWNLOADED]],
            // Extracting file is NOT extractable
            [[ModelFile.State.EXTRACTING, 100, 100], [false, ViewFile.Status.EXTRACTING]],
            // Extracted file is extractable
            [[ModelFile.State.EXTRACTED, 100, 100], [true, ViewFile.Status.EXTRACTED]],
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    const resultVector = testVectors[count][1];
                    expect(file!.isExtractable).toBe(resultVector[0]);
                    expect(file!.status).toBe(resultVector[1]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            const testVector = vector[0];
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                state: testVector[0],
                local_size: testVector[1] ?? undefined,
                remote_size: testVector[2] ?? undefined,
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    // it("should sort view files by status then name", fakeAsync(() => {
    //     // Test vectors to create model file
    //     // name, ModelFile.State, local size, remote size
    //     let testVector: any[][] = [
    //         ["a", ModelFile.State.DEFAULT, null, 100],
    //         ["b", ModelFile.State.DEFAULT, 100, null],
    //         ["c", ModelFile.State.DEFAULT, 50, 100],
    //         ["d", ModelFile.State.DELETED, null, 100],
    //         ["e", ModelFile.State.QUEUED, null, 100],
    //         ["f", ModelFile.State.DOWNLOADING, 50, 100],
    //         ["g", ModelFile.State.DOWNLOADED, 50, 100],
    //         ["h", ModelFile.State.EXTRACTING, 50, 100],
    //         ["i", ModelFile.State.EXTRACTED, 50, 100]
    //     ];
    //
    //     // Except result vector in order of view file name and state
    //     let resultVector: any[][] = [
    //         ["h", ViewFile.Status.EXTRACTING],
    //         ["f", ViewFile.Status.DOWNLOADING],
    //         ["e", ViewFile.Status.QUEUED],
    //         ["i", ViewFile.Status.EXTRACTED],
    //         ["g", ViewFile.Status.DOWNLOADED],
    //         ["c", ViewFile.Status.STOPPED],
    //         ["a", ViewFile.Status.DEFAULT],
    //         ["b", ViewFile.Status.DEFAULT],
    //         ["d", ViewFile.Status.DELETED]
    //     ];
    //
    //     let model = Immutable.Map<string, ModelFile>();
    //     for(let vector of testVector) {
    //         model = model.set(vector[0], new ModelFile({
    //             name: vector[0],
    //             state: vector[1],
    //             local_size: vector[2],
    //             remote_size: vector[3],
    //         }));
    //     }
    //     mockModelService._files.next(model);
    //     tick();
    //
    //     let count = 0;
    //     viewService.files.subscribe({
    //         next: list => {
    //             expect(list.size).toBe(resultVector.length);
    //             resultVector.forEach((item, index) => {
    //                 let file = list.get(index);
    //                 expect(file!.name).toBe(item[0]);
    //                 expect(file!.status).toBe(item[1]);
    //             });
    //             count++;
    //         }
    //     });
    //     tick();
    //     expect(count).toBe(1);
    // }));

    it("should correctly set and unset the selected file", fakeAsync(() => {
        let model = Immutable.Map<string, ModelFile>();
        model = model.set("a", new ModelFile({name: "a"}));
        model = model.set("b", new ModelFile({name: "b"}));
        model = model.set("c", new ModelFile({name: "c"}));

        let expectedSelectedFileIndex = -1;

        mockModelService._files.next(model);
        tick();

        let viewFileList;
        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                viewFileList = list;
                expect(list.size).toBe(3);
                expect(list.get(0)!.name).toBe("a");
                expect(list.get(1)!.name).toBe("b");
                expect(list.get(2)!.name).toBe("c");
                list.forEach((item, index) => {
                    // Only 1 file is selected at a time
                    if(index === expectedSelectedFileIndex) {
                        expect(item.isSelected).toBe(true);
                    } else {
                        expect(item.isSelected).toBe(false);
                    }
                });
                count++;
            }
        });

        tick();
        expect(count).toBe(1);

        // select "a"
        expectedSelectedFileIndex = 0;
        viewService.setSelected(viewFileList!.get(0));
        tick();
        expect(count).toBe(2);

        // unselect "a"
        expectedSelectedFileIndex = -1;
        viewService.unsetSelected();
        tick();
        expect(count).toBe(3);

        // select "b"
        expectedSelectedFileIndex = 1;
        viewService.setSelected(viewFileList!.get(1));
        tick();
        expect(count).toBe(4);

        // select "c"
        expectedSelectedFileIndex = 2;
        viewService.setSelected(viewFileList!.get(2));
        tick();
        expect(count).toBe(5);

        // select "b" again
        expectedSelectedFileIndex = 1;
        viewService.setSelected(viewFileList!.get(1));
        tick();
        expect(count).toBe(6);

        // unselect "b"
        expectedSelectedFileIndex = -1;
        viewService.unsetSelected();
        tick();
        expect(count).toBe(7);
        sub.unsubscribe();
    }));

    it("should should correctly set ViewFile isLocallyDeletable", fakeAsync(() => {
        // Test and expected result vectors
        // test - [ModelFile.State, local size, remote size]
        // result - [isLocallyDeletable, ViewFile.Status]
        const testVectors: TestVector[] = [
            // Default remote file is NOT locally deletable
            [[ModelFile.State.DEFAULT, null as unknown as number, 100], [false, ViewFile.Status.DEFAULT]],
            // Default local file is locally deletable
            [[ModelFile.State.DEFAULT, 100, null as unknown as number], [true, ViewFile.Status.DEFAULT]],
            // Stopped file is locally deletable
            [[ModelFile.State.DEFAULT, 50, 100], [true, ViewFile.Status.STOPPED]],
            // Deleted file is NOT locally deletable
            [[ModelFile.State.DELETED, null as unknown as number, 100], [false, ViewFile.Status.DELETED]],
            // Queued file is NOT locally deletable
            [[ModelFile.State.QUEUED, null as unknown as number, 100], [false, ViewFile.Status.QUEUED]],
            // Downloading file is NOT locally deletable
            [[ModelFile.State.DOWNLOADING, 10, 100], [false, ViewFile.Status.DOWNLOADING]],
            // Downloaded file is locally deletable
            [[ModelFile.State.DOWNLOADED, 100, 100], [true, ViewFile.Status.DOWNLOADED]],
            // Extracting file is NOT locally deletable
            [[ModelFile.State.EXTRACTING, 100, 100], [false, ViewFile.Status.EXTRACTING]],
            // Extracted file is locally deletable
            [[ModelFile.State.EXTRACTED, 100, 100], [true, ViewFile.Status.EXTRACTED]],
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    const resultVector = testVectors[count][1];
                    expect(file!.isLocallyDeletable).toBe(resultVector[0]);
                    expect(file!.status).toBe(resultVector[1]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            const testVector = vector[0];
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                state: testVector[0],
                local_size: testVector[1] ?? undefined,
                remote_size: testVector[2] ?? undefined,
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    it("should should correctly set ViewFile isRemotelyDeletable", fakeAsync(() => {
        // Test and expected result vectors
        // test - [ModelFile.State, local size, remote size]
        // result - [isRemotelyDeletable, ViewFile.Status]
        const testVectors: TestVector[] = [
            // Default remote file is remotely deletable
            [[ModelFile.State.DEFAULT, null as unknown as number, 100], [true, ViewFile.Status.DEFAULT]],
            // Default local file is NOT remotely deletable
            [[ModelFile.State.DEFAULT, 100, null as unknown as number], [false, ViewFile.Status.DEFAULT]],
            // Stopped file is remotely deletable
            [[ModelFile.State.DEFAULT, 50, 100], [true, ViewFile.Status.STOPPED]],
            // Deleted file is remotely deletable
            [[ModelFile.State.DELETED, null as unknown as number, 100], [true, ViewFile.Status.DELETED]],
            // Queued file is NOT remotely deletable
            [[ModelFile.State.QUEUED, null as unknown as number, 100], [false, ViewFile.Status.QUEUED]],
            // Downloading file is NOT remotely deletable
            [[ModelFile.State.DOWNLOADING, 10, 100], [false, ViewFile.Status.DOWNLOADING]],
            // Downloaded file is remotely deletable
            [[ModelFile.State.DOWNLOADED, 100, 100], [true, ViewFile.Status.DOWNLOADED]],
            // Extracting file is NOT remotely deletable
            [[ModelFile.State.EXTRACTING, 100, 100], [false, ViewFile.Status.EXTRACTING]],
            // Extracted file is remotely deletable
            [[ModelFile.State.EXTRACTED, 100, 100], [true, ViewFile.Status.EXTRACTED]],
        ];

        let count = -1;
        const sub = viewService.files.subscribe({
            next: list => {
                // Ignore first
                if(count >= 0) {
                    expect(list.size).toBe(1);
                    const file = list.get(0)!;
                    const resultVector = testVectors[count][1];
                    expect(file!.isRemotelyDeletable).toBe(resultVector[0]);
                    expect(file!.status).toBe(resultVector[1]);
                }
                count++;
            }
        });
        tick();
        expect(count).toBe(0);

        // Send over the test vectors
        for(const vector of testVectors) {
            const testVector = vector[0];
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("a", new ModelFile({
                name: "a",
                state: testVector[0],
                local_size: testVector[1] ?? undefined,
                remote_size: testVector[2] ?? undefined,
            }));
            mockModelService._files.next(model);
            tick();
        }
        expect(count).toBe(testVectors.length);
        sub.unsubscribe();
    }));

    it("should not filter any files by default", fakeAsync(() => {
        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        const sub = viewService.filteredFiles.subscribe({
            next: list => {
                viewFiles = list;
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        expect(viewFiles.size).toBe(8);
        sub.unsubscribe();
    }));

    it("should apply filter criteria correctly", fakeAsync(() => {
        class TestCriteria implements ViewFileFilterCriteria {
            meetsCriteria(viewFile: ViewFile): boolean {
                return viewFile.status === ViewFile.Status.QUEUED ||
                    viewFile.status === ViewFile.Status.EXTRACTED;
            }

        }
        viewService.setFilterCriteria(new TestCriteria());

        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);
        tick();

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        let viewFilesMap: Map<string, ViewFile> = null!;
        const sub = viewService.filteredFiles.subscribe({
            next: list => {
                viewFiles = list;
                viewFilesMap = new Map<string, ViewFile>();
                list.forEach(value => viewFilesMap.set(value.name!, value));
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        expect(viewFiles.size).toBe(3);
        expect(viewFilesMap.has("tofu")).toBe(true);
        expect(viewFilesMap.has("flower")).toBe(true);
        expect(viewFilesMap.has("blueman")).toBe(true);
        sub.unsubscribe();
    }));

    it("should resend filtered files on criteria change", fakeAsync(() => {
        class TestCriteria implements ViewFileFilterCriteria {
            constructor(public flag: boolean) {}
            meetsCriteria(viewFile: ViewFile): boolean {
                if (this.flag) {
                    return viewFile.status === ViewFile.Status.QUEUED;
                } else {
                    return viewFile.status === ViewFile.Status.EXTRACTED;
                }
            }

        }
        viewService.setFilterCriteria(new TestCriteria(true));

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        let viewFilesMap: Map<string, ViewFile> = null!;
        const sub = viewService.filteredFiles.subscribe({
            next: list => {
                viewFiles = list;
                viewFilesMap = new Map<string, ViewFile>();
                list.forEach(value => viewFilesMap.set(value.name!, value));
                count++;
            }
        });
        expect(count).toBe(1);

        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);
        tick();

        expect(count).toBe(2);
        expect(viewFiles.size).toBe(2);
        expect(viewFilesMap.has("tofu")).toBe(true);
        expect(viewFilesMap.has("flower")).toBe(true);

        // Update the filter criteria
        viewService.setFilterCriteria(new TestCriteria(false));

        expect(count).toBe(3);
        expect(viewFiles.size).toBe(1);
        expect(viewFilesMap.has("blueman")).toBe(true);
        sub.unsubscribe();
    }));

    it("should not sort files by default", fakeAsync(() => {
        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        const sub = viewService.files.subscribe({
            next: list => {
                viewFiles = list;
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        expect(viewFiles.size).toBe(8);
        expect(viewFiles.get(0)!.name).toBe("aaaa");
        expect(viewFiles.get(1)!.name).toBe("tofu");
        expect(viewFiles.get(2)!.name).toBe("flower");
        expect(viewFiles.get(3)!.name).toBe("power");
        expect(viewFiles.get(4)!.name).toBe("max");
        expect(viewFiles.get(5)!.name).toBe("mrx");
        expect(viewFiles.get(6)!.name).toBe("blueman");
        expect(viewFiles.get(7)!.name).toBe("spicy");
        sub.unsubscribe();
    }));

    it("should sort new model correctly", fakeAsync(() => {
        const comparator: ViewFileComparator = function(a: ViewFile, b: ViewFile) {
            // alphabetical order
            return a.name!.localeCompare(b.name!);
        };
        viewService.setComparator(comparator);

        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        const sub = viewService.files.subscribe({
            next: list => {
                viewFiles = list;
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        expect(viewFiles.size).toBe(8);
        expect(viewFiles.get(0)!.name).toBe("aaaa");
        expect(viewFiles.get(1)!.name).toBe("blueman");
        expect(viewFiles.get(2)!.name).toBe("flower");
        expect(viewFiles.get(3)!.name).toBe("max");
        expect(viewFiles.get(4)!.name).toBe("mrx");
        expect(viewFiles.get(5)!.name).toBe("power");
        expect(viewFiles.get(6)!.name).toBe("spicy");
        expect(viewFiles.get(7)!.name).toBe("tofu");
        sub.unsubscribe();
    }));

    it("should sort existing model on setComparator", fakeAsync(() => {
        const model = Immutable.Map({
            "aaaa": new ModelFile({name: "aaaa", state: ModelFile.State.DEFAULT}),
            "tofu": new ModelFile({name: "tofu", state: ModelFile.State.QUEUED}),
            "flower": new ModelFile({name: "flower", state: ModelFile.State.QUEUED}),
            "power": new ModelFile({name: "power", state: ModelFile.State.DOWNLOADING}),
            "max": new ModelFile({name: "max", state: ModelFile.State.DOWNLOADED}),
            "mrx": new ModelFile({name: "mrx", state: ModelFile.State.EXTRACTING}),
            "blueman": new ModelFile({name: "blueman", state: ModelFile.State.EXTRACTED}),
            "spicy": new ModelFile({name: "spicy", state: ModelFile.State.DELETED}),
        });
        mockModelService._files.next(model);

        let count = 0;
        let viewFiles: Immutable.List<ViewFile> = null!;
        const sub = viewService.files.subscribe({
            next: list => {
                viewFiles = list;
                count++;
            }
        });
        tick();
        expect(count).toBe(1);

        const comparator: ViewFileComparator = function(a: ViewFile, b: ViewFile) {
            // reverse alphabetical order
            return -1 * a.name!.localeCompare(b.name!);
        };
        viewService.setComparator(comparator);
        tick();

        expect(count).toBe(2);
        expect(viewFiles.size).toBe(8);
        expect(viewFiles.get(0)!.name).toBe("tofu");
        expect(viewFiles.get(1)!.name).toBe("spicy");
        expect(viewFiles.get(2)!.name).toBe("power");
        expect(viewFiles.get(3)!.name).toBe("mrx");
        expect(viewFiles.get(4)!.name).toBe("max");
        expect(viewFiles.get(5)!.name).toBe("flower");
        expect(viewFiles.get(6)!.name).toBe("blueman");
        expect(viewFiles.get(7)!.name).toBe("aaaa");
        sub.unsubscribe();
    }));

    // =========================================================================
    // Bulk Selection Clear on Filter/Sort Change Tests
    // =========================================================================

    it("should clear bulk selection when filter criteria changes", fakeAsync(() => {
        const model = Immutable.Map({
            "file1": new ModelFile({name: "file1", state: ModelFile.State.DEFAULT}),
            "file2": new ModelFile({name: "file2", state: ModelFile.State.QUEUED}),
            "file3": new ModelFile({name: "file3", state: ModelFile.State.DOWNLOADED}),
        });
        mockModelService._files.next(model);
        tick();

        // Select some files
        fileSelectionService.select("file1");
        fileSelectionService.select("file2");
        expect(fileSelectionService.getSelectedCount()).toBe(2);

        // Change filter criteria
        class TestCriteria implements ViewFileFilterCriteria {
            meetsCriteria(viewFile: ViewFile): boolean {
                return viewFile.status === ViewFile.Status.QUEUED;
            }
        }
        viewService.setFilterCriteria(new TestCriteria());

        // Selection should be cleared
        expect(fileSelectionService.getSelectedCount()).toBe(0);
    }));

    it("should clear bulk selection when comparator changes", fakeAsync(() => {
        const model = Immutable.Map({
            "file1": new ModelFile({name: "file1", state: ModelFile.State.DEFAULT}),
            "file2": new ModelFile({name: "file2", state: ModelFile.State.QUEUED}),
            "file3": new ModelFile({name: "file3", state: ModelFile.State.DOWNLOADED}),
        });
        mockModelService._files.next(model);
        tick();

        // Select some files
        fileSelectionService.select("file1");
        fileSelectionService.select("file3");
        expect(fileSelectionService.getSelectedCount()).toBe(2);

        // Change sort comparator
        const comparator: ViewFileComparator = (a: ViewFile, b: ViewFile) => {
            return a.name!.localeCompare(b.name!);
        };
        viewService.setComparator(comparator);

        // Selection should be cleared
        expect(fileSelectionService.getSelectedCount()).toBe(0);
    }));

    // =========================================================================
    // FIX-01 DELETED isQueueable regression (Wave 1 characterization — D-01)
    // =========================================================================
    //
    // User symptom: when a DELETED file is selected, the bulk bar does not
    // expose the Queue ("Re-Queue from Remote") action. Prior executor traced
    // the silent failure to createViewFile() in view-file.service.ts: the
    // null-normalization (lines 303-306) zeroes `remote_size: null` to
    // `remoteSize = 0`, then the `remoteSize > 0` guard in the isQueueable
    // predicate (lines 348-351) forces isQueueable = false even for DELETED
    // rows that the backend reports as null-remote-size.
    //
    // The existing isQueueable test vector at line 283 covers
    // [DELETED, null, 100] → [true, DELETED] (remote_size = 100 passes
    // the guard). It does NOT cover [DELETED, null, null] which is the
    // backend's representation of a freshly-deleted file with no remaining
    // remote-size metadata — the user's reproduced scenario.
    //
    // Wave 1 commits these red. Wave 2 drives them green with a minimal
    // edit to the `remoteSize > 0` guard in view-file.service.ts (D-02
    // candidate #1, confirmed by prior analysis).
    it("should map a ModelFile hold_reason to ViewFile holdReason", fakeAsync(() => {
        let model = Immutable.Map<string, ModelFile>();
        model = model.set("held.mkv", new ModelFile({
            name: "held.mkv",
            state: ModelFile.State.DEFAULT,
            remote_size: 1024,
            hold_reason: "still_downloading"
        }));
        model = model.set("free.mkv", new ModelFile({
            name: "free.mkv",
            state: ModelFile.State.DEFAULT,
            remote_size: 1024
        }));
        mockModelService._files.next(model);
        tick();

        let count = 0;
        const sub = viewService.files.subscribe({
            next: list => {
                const byName = new Map(list.toArray().map(f => [f.name, f]));
                expect(byName.get("held.mkv")!.holdReason).toBe("still_downloading");
                expect(byName.get("free.mkv")!.holdReason).toBeNull();
                count++;
            }
        });
        tick();
        expect(count).toBe(1);
        sub.unsubscribe();
    }));

    describe("Held state and staged copies", () => {
        // Feeds one model file through the service and returns its view file
        function viewOf(props: Partial<ModelFile>): ViewFile {
            let latest: Immutable.List<ViewFile> | null = null;
            const sub = viewService.files.subscribe(list => latest = list);
            let model = Immutable.Map<string, ModelFile>();
            model = model.set("x", new ModelFile({name: "x", ...props}));
            mockModelService._files.next(model);
            tick();
            sub.unsubscribe();
            const list = latest as Immutable.List<ViewFile> | null;
            expect(list).not.toBeNull();
            expect(list!.size).toBe(1);
            return list!.get(0)!;
        }

        it("maps HELD to HELD even with positive local and remote sizes", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, local_size: 40, remote_size: 100,
                staged_reason: "collision"});
            expect(f.status).toBe(ViewFile.Status.HELD);
            expect(f.stagedReason).toBe("collision");
        }));

        it("keeps an unverified notice over a full-size copy Held", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, local_size: 100, remote_size: 100,
                staged_reason: "unverified", staged_size: null, has_staged_copy: false});
            expect(f.status).toBe(ViewFile.Status.HELD);
            expect(f.isNoticeDismissible).toBe(true);
            expect(f.isLocallyDeletable).toBe(false);
            expect(f.isExtractable).toBe(false);
            expect(f.isQueueable).toBe(false);
        }));

        it("shows a restart-interrupted staged partial as Pending", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 40, remote_size: 100,
                staged_stopped: false});
            expect(f.status).toBe(ViewFile.Status.DEFAULT);
        }));

        it("shows a user-stopped staged partial as Failed", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 40, remote_size: 100,
                staged_stopped: true});
            expect(f.status).toBe(ViewFile.Status.STOPPED);
        }));

        it("keeps today's rule when there is no staging record", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 40, remote_size: 100,
                staged_stopped: null});
            expect(f.status).toBe(ViewFile.Status.STOPPED);
        }));

        it("keeps today's rule for an empty local copy", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 0, remote_size: 100,
                staged_stopped: true});
            expect(f.status).toBe(ViewFile.Status.DEFAULT);
        }));

        it("Held collision with a staged copy offers only Delete staged copy", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, local_size: 10, remote_size: 100,
                staged_reason: "collision", has_staged_copy: true, staged_size: 10});
            expect(f.isStagedDeletable).toBe(true);
            expect(f.isNoticeDismissible).toBe(false);
            expect(f.isLocallyDeletable).toBe(false);
            expect(f.isExtractable).toBe(false);
            expect(f.isQueueable).toBe(false);
            expect(f.isRemotelyDeletable).toBe(false);
        }));

        it("pre-start collision has nothing to delete", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, remote_size: 100,
                staged_reason: "collision", has_staged_copy: false, staged_size: null});
            expect(f.isStagedDeletable).toBe(false);
        }));

        it("retained staging with an unmeasured size is still deletable", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, local_size: 10, remote_size: 100,
                staged_reason: "source_gone", has_staged_copy: true, staged_size: null});
            expect(f.isStagedDeletable).toBe(true);
            expect(f.isLocallyDeletable).toBe(false);
            expect(f.isExtractable).toBe(false);
        }));

        it("unverified notice without a staged copy is dismissible only", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, staged_reason: "unverified",
                has_staged_copy: false});
            expect(f.isNoticeDismissible).toBe(true);
            expect(f.isStagedDeletable).toBe(false);
        }));

        it("unverified notice never offers Delete staged copy", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.HELD, staged_reason: "unverified",
                has_staged_copy: true});
            expect(f.isStagedDeletable).toBe(false);
        }));

        it("Failed with a staged copy offers Delete staged copy, not Delete Local", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 4, remote_size: 100,
                staged_stopped: true, has_staged_copy: true, staged_size: 4});
            expect(f.status).toBe(ViewFile.Status.STOPPED);
            expect(f.isStagedDeletable).toBe(true);
            expect(f.isLocallyDeletable).toBe(false);
            expect(f.isExtractable).toBe(false);
            expect(f.isQueueable).toBe(true);
        }));

        it("Pending with a staged copy offers Delete staged copy, not Delete Local", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 4, remote_size: 100,
                staged_stopped: false, has_staged_copy: true, staged_size: 4});
            expect(f.status).toBe(ViewFile.Status.DEFAULT);
            expect(f.isStagedDeletable).toBe(true);
            expect(f.isLocallyDeletable).toBe(false);
            expect(f.isQueueable).toBe(true);
        }));

        it("Pending with a staged copy and no local size is staged-deletable", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: null as unknown as number,
                remote_size: 100, has_staged_copy: true, staged_size: null});
            expect(f.status).toBe(ViewFile.Status.DEFAULT);
            expect(f.isStagedDeletable).toBe(true);
            expect(f.isLocallyDeletable).toBe(false);
        }));

        it("Failed without a staged copy keeps Delete Local", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 40, remote_size: 100,
                has_staged_copy: false});
            expect(f.status).toBe(ViewFile.Status.STOPPED);
            expect(f.isLocallyDeletable).toBe(true);
            expect(f.isStagedDeletable).toBe(false);
        }));

        it("the server flag decides, not the staged size", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DEFAULT, local_size: 40, remote_size: 100,
                has_staged_copy: false, staged_size: 4});
            expect(f.isStagedDeletable).toBe(false);
        }));

        it("Downloaded without a staged copy is deletable and extractable as today", fakeAsync(() => {
            const f = viewOf({state: ModelFile.State.DOWNLOADED, local_size: 100, remote_size: 100,
                has_staged_copy: false});
            expect(f.status).toBe(ViewFile.Status.DOWNLOADED);
            expect(f.isLocallyDeletable).toBe(true);
            expect(f.isExtractable).toBe(true);
            expect(f.isStagedDeletable).toBe(false);
            expect(f.isNoticeDismissible).toBe(false);
        }));
    });

    describe("FIX-01 DELETED isQueueable regression", () => {
        it("DELETED + remote_size=null must be queueable (RED target)", fakeAsync(() => {
            let count = -1;
            const sub = viewService.files.subscribe({
                next: list => {
                    // Ignore first empty emission
                    if (count >= 0) {
                        expect(list.size).toBe(1);
                        const file = list.get(0)!;
                        expect(file!.status)
                            .withContext("status should map to ViewFile.Status.DELETED")
                            .toBe(ViewFile.Status.DELETED);
                        expect(file!.isQueueable)
                            .withContext("DELETED rows must remain queueable even when " +
                                         "backend reports remote_size=null (FIX-01)")
                            .toBe(true);
                    }
                    count++;
                }
            });
            tick();
            expect(count).toBe(0);

            let model = Immutable.Map<string, ModelFile>();
            model = model.set("deleted-file.mkv", new ModelFile({
                name: "deleted-file.mkv",
                state: ModelFile.State.DELETED,
                local_size: null as unknown as number,
                remote_size: null as unknown as number,
            }));
            mockModelService._files.next(model);
            tick();

            expect(count).toBe(1);
            sub.unsubscribe();
        }));

        it("DELETED + remote_size>0 is queueable (GREEN control)", fakeAsync(() => {
            let count = -1;
            const sub = viewService.files.subscribe({
                next: list => {
                    // Ignore first empty emission
                    if (count >= 0) {
                        expect(list.size).toBe(1);
                        const file = list.get(0)!;
                        expect(file!.status)
                            .withContext("status should map to ViewFile.Status.DELETED")
                            .toBe(ViewFile.Status.DELETED);
                        expect(file!.isQueueable)
                            .withContext("DELETED row with positive remote_size is queueable " +
                                         "(pins the null-remote-size trigger)")
                            .toBe(true);
                    }
                    count++;
                }
            });
            tick();
            expect(count).toBe(0);

            let model = Immutable.Map<string, ModelFile>();
            model = model.set("deleted-file.mkv", new ModelFile({
                name: "deleted-file.mkv",
                state: ModelFile.State.DELETED,
                local_size: null as unknown as number,
                remote_size: 1024,
            }));
            mockModelService._files.next(model);
            tick();

            expect(count).toBe(1);
            sub.unsubscribe();
        }));
    });
});
