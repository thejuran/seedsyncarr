import * as Immutable from "immutable";

import {ModelFile, ModelFileJson} from "../../../../services/files/model-file";

describe("Testing model file initialization", () => {
    // Backend sends timestamps as strings; typed looser than ModelFileJson
    let baseJson: Record<string, unknown>;
    let baseModelFile: ModelFile;

    beforeEach(() => {
        baseJson = {
            name: "File.One",
            is_dir: false,
            local_size: 1234,
            remote_size: 4567,
            state: "default",
            downloading_speed: 99,
            eta: 54,
            full_path: "/full/path/to/file.one",
            is_extractable: true,
            local_created_timestamp: "1541828418.0",
            local_modified_timestamp: "1541828418.9439101",
            remote_created_timestamp: "1541828418.0",
            remote_modified_timestamp: "1541828418.9439101",
            children: []
        };
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
    });

    it("should be immutable", () => {
        expect(baseModelFile instanceof Immutable.Record).toBe(true);
    });

    it("should have an immutable container of children", () => {
        expect(baseModelFile.children instanceof Immutable.Set).toBe(true);
    });

    it("should read the staged fields of a held file", () => {
        baseJson.state = "held";
        baseJson.staged_reason = "collision";
        baseJson.staged_size = 1400;
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.HELD);
        expect(baseModelFile.staged_reason).toBe("collision");
        expect(baseModelFile.staged_size).toBe(1400);
    });

    it("should default the staged reason and size to null", () => {
        expect(baseModelFile.staged_reason).toBeNull();
        expect(baseModelFile.staged_size).toBeNull();
    });

    it("should keep staged_stopped as a boolean and default it to null", () => {
        expect(baseModelFile.staged_stopped).toBeNull();
        baseJson.staged_stopped = true;
        expect(ModelFile.fromJson(baseJson as unknown as ModelFileJson).staged_stopped).toBe(true);
        baseJson.staged_stopped = false;
        expect(ModelFile.fromJson(baseJson as unknown as ModelFileJson).staged_stopped).toBe(false);
    });

    it("should read has_staged_copy as a boolean, false when missing", () => {
        expect(baseModelFile.has_staged_copy).toBe(false);
        baseJson.has_staged_copy = true;
        expect(ModelFile.fromJson(baseJson as unknown as ModelFileJson).has_staged_copy).toBe(true);
        baseJson.has_staged_copy = false;
        expect(ModelFile.fromJson(baseJson as unknown as ModelFileJson).has_staged_copy).toBe(false);
    });

    it("should correctly initialize all states", () => {
        baseJson.state = "default";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.DEFAULT);
        baseJson.state = "queued";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.QUEUED);
        baseJson.state = "downloading";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.DOWNLOADING);
        baseJson.state = "downloaded";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.DOWNLOADED);
        baseJson.state = "deleted";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.DELETED);
        baseJson.state = "extracting";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.EXTRACTING);
        baseJson.state = "extracted";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.state).toBe(ModelFile.State.EXTRACTED);
    });

    it("should initialize with correct values", () => {
        expect(baseModelFile.name).toBe("File.One");
        expect(baseModelFile.is_dir).toBe(false);
        expect(baseModelFile.local_size).toBe(1234);
        expect(baseModelFile.remote_size).toBe(4567);
        expect(baseModelFile.state).toBe(ModelFile.State.DEFAULT);
        expect(baseModelFile.downloading_speed).toBe(99);
        expect(baseModelFile.eta).toBe(54);
        expect(baseModelFile.full_path).toBe("/full/path/to/file.one");
        expect(baseModelFile.is_extractable).toBe(true);
        expect(baseModelFile.local_created_timestamp).toEqual(new Date("November 9, 2018 21:40:18 PST"));
        expect(baseModelFile.local_modified_timestamp).toEqual(new Date(1541828418943));
        expect(baseModelFile.remote_created_timestamp).toEqual(new Date("November 9, 2018 21:40:18 PST"));
        expect(baseModelFile.remote_modified_timestamp).toEqual(new Date(1541828418943));
        expect(baseModelFile.children.size).toBe(0);
    });

    it("should initialize null timestamps correctly", () => {
        baseJson.local_created_timestamp = null;
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.local_created_timestamp).toBeNull();
        baseJson.local_modified_timestamp = null;
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.local_modified_timestamp).toBeNull();
        baseJson.remote_created_timestamp = null;
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.remote_created_timestamp).toBeNull();
        baseJson.remote_modified_timestamp = null;
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.remote_modified_timestamp).toBeNull();
    });

    it("should read hold_reason from the backend JSON", () => {
        baseJson.hold_reason = "still_downloading";
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.hold_reason).toBe("still_downloading");
    });

    it("should default hold_reason to null when an older backend omits it", () => {
        expect(baseModelFile.hold_reason).toBeNull();
    });

    it("should correctly initialize children", () => {
        baseJson.children = [
            {
                name: "a",
                is_dir: true,
                local_size: 1,
                remote_size: 11,
                state: "default",
                downloading_speed: 111,
                eta: 1111,
                full_path: "root/a",
                is_extractable: true,
                children: [
                    {
                        name: "aa",
                        is_dir: false,
                        local_size: 1,
                        remote_size: 11,
                        state: "default",
                        downloading_speed: 111,
                        eta: 1111,
                        full_path: "root/a/aa",
                        is_extractable: true,
                        children: []
                    },
                ]
            },
            {
                name: "b",
                is_dir: false,
                local_size: 2,
                remote_size: 22,
                state: "default",
                downloading_speed: 222,
                eta: 2222,
                full_path: "root/b",
                is_extractable: false,
                children: []
            }
        ];
        baseModelFile = ModelFile.fromJson(baseJson as unknown as ModelFileJson);
        expect(baseModelFile.children.size).toBe(2);

        const a = baseModelFile.children.find((value: ModelFile) => {return value.name === "a";});
        expect(a!.name).toBe("a");
        expect(a!.is_dir).toBe(true);
        expect(a!.local_size).toBe(1);
        expect(a!.remote_size).toBe(11);
        expect(a!.state).toBe(ModelFile.State.DEFAULT);
        expect(a!.downloading_speed).toBe(111);
        expect(a!.eta).toBe(1111);
        expect(a!.full_path).toBe("root/a");
        expect(a!.is_extractable).toBe(true);
        expect(a!.children.size).toBe(1);

        const aa = a!.children.find((value: ModelFile) => {return value.name === "aa";});
        expect(aa!.name).toBe("aa");
        expect(aa!.is_dir).toBe(false);
        expect(aa!.local_size).toBe(1);
        expect(aa!.remote_size).toBe(11);
        expect(aa!.state).toBe(ModelFile.State.DEFAULT);
        expect(aa!.downloading_speed).toBe(111);
        expect(aa!.eta).toBe(1111);
        expect(aa!.full_path).toBe("root/a/aa");
        expect(aa!.is_extractable).toBe(true);
        expect(aa!.children.size).toBe(0);

        const b = baseModelFile.children.find((value: ModelFile) => {return value.name === "b";});
        expect(b!.name).toBe("b");
        expect(b!.is_dir).toBe(false);
        expect(b!.local_size).toBe(2);
        expect(b!.remote_size).toBe(22);
        expect(b!.state).toBe(ModelFile.State.DEFAULT);
        expect(b!.downloading_speed).toBe(222);
        expect(b!.eta).toBe(2222);
        expect(b!.full_path).toBe("root/b");
        expect(b!.is_extractable).toBe(false);
        expect(b!.children.size).toBe(0);
    });
});
