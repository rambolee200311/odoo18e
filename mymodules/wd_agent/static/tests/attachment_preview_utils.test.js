import { expect, test } from "@odoo/hoot";
import { getAttachmentExtension, getOnlyofficePreviewUrl, isOnlyofficePreviewable } from "../src/js/attachment_preview_utils";

const formats = [
    { name: "xlsx", actions: ["view", "edit"] },
    { name: "docx", actions: ["view", "edit"] },
    { name: "txt", actions: ["edit"] },
];

test("shows preview only for formats with a read-only view action", () => {
    expect(isOnlyofficePreviewable("CMR.xlsx", formats)).toBe(true);
    expect(isOnlyofficePreviewable("report.DOCX", formats)).toBe(true);
    expect(isOnlyofficePreviewable("notes.txt", formats)).toBe(false);
    expect(isOnlyofficePreviewable("unknown.bin", formats)).toBe(false);
    expect(isOnlyofficePreviewable("", formats)).toBe(false);
    expect(getAttachmentExtension("CMR_OO202611092750_Final.xlsx")).toBe("XLSX");
    expect(getAttachmentExtension("README")).toBe("");
    expect(getAttachmentExtension(".hidden")).toBe("");
    expect(getOnlyofficePreviewUrl({ id: 17795, name: "CMR final.xlsx" })).toBe(
        "/onlyoffice/preview?url=%2Fonlyoffice%2Ffile%2Fcontent%2F17795&title=CMR%20final.xlsx"
    );
});
