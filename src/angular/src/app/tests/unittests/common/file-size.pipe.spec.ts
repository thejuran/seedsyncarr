import {FileSizePipe} from "../../../common/file-size.pipe";


type Case = [bytes: number | null | undefined, precision: number | undefined, label: string];

describe("FileSizePipe", () => {
    let pipe: FileSizePipe;

    beforeEach(() => {
        pipe = new FileSizePipe();
    });

    function expectLabels(cases: Case[]): void {
        for (const [bytes, precision, label] of cases) {
            expect(pipe.transform(bytes, precision))
                .withContext(`transform(${bytes}, ${precision})`)
                .toBe(label);
        }
    }

    it("keeps the basics", () => {
        expectLabels([
            [0, undefined, "0 B"],
            [null, undefined, "0 B"],
            [undefined, undefined, "0 B"],
            [NaN, undefined, "?"],
            [Infinity, undefined, "?"],
            [1024, undefined, "1 KB"],
            [1536, 2, "1.5 KB"],
            [1536, 1, "2 KB"],
            // A precision below 1 counts as 1.
            [1536, 0, "2 KB"],
            [1503238553, undefined, "1.4 GB"],
        ]);
    });

    it("three significant digits, the precision of the dashboard rows", () => {
        expectLabels([
            [14231064617, 3, "13.3 GB"],
            [548405248, 3, "523 MB"],
            [1514000000, 3, "1.41 GB"],
            [1503238553, 3, "1.4 GB"],
            [5000, 3, "4.88 KB"],
            [5695474810, 3, "5.3 GB"],
            [28466273473, 3, "26.5 GB"],
        ]);
    });

    it("why the rows ask for three", () => {
        expectLabels([
            [14231064617, 1, "10 GB"],
            [548405248, 1, "500 MB"],
            [548405248, 2, "520 MB"],
            [1514000000, 2, "1.4 GB"],
        ]);
    });

    it("value and unit parts", () => {
        expect(pipe.transform(14231064617, 3, "value")).toBe("13.3");
        expect(pipe.transform(14231064617, 3, "unit")).toBe("GB");
    });

    it("shows 1000 to 1023 of a unit to the nearest ten (known limit of three digits)", () => {
        expectLabels([
            [1072693248, 3, "1020 MB"],
            [1023, 3, "1020 B"],
        ]);
    });

    it("does not throw for a very large number", () => {
        const label = pipe.transform(Number.MAX_VALUE);
        expect(label.endsWith(" PB")).withContext(label).toBe(true);
    });

    describe("sizes of the e2e seedbox fixtures at precision 3 (keep in step with src/e2e/tests/dashboard.page.spec.ts)",
        () => {
            const FIXTURES: [name: string, bytes: number, label: string][] = [
                ["áßç déÀ.mp4", 859716, "840 KB"],
                ["clients.jpg", 37337, "36.5 KB"],
                ["crispycat", 1609031, "1.53 MB"],
                ["documentation.png", 9094, "8.88 KB"],
                ["goose", 2917541, "2.78 MB"],
                ["illusion.jpg", 2097152, "2 MB"],
                ["joke", 171985, "168 KB"],
                ["testing.gif", 9386888, "8.95 MB"],
                ["üæÒ", 72493, "70.8 KB"],
            ];

            FIXTURES.forEach(([name, bytes, label]) => {
                it(`formats '${name}' (${bytes} bytes) as ${label}`, () => {
                    expect(pipe.transform(bytes, 3)).toBe(label);
                });
            });
        });
});
