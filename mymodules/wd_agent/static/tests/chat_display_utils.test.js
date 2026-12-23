import { beforeEach, expect, test } from "@odoo/hoot";
import { patchTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { localization } from "@web/core/l10n/localization";
import {
    formatMessageTimestamp,
    getAvatarInitials,
    getDisplayMessageBody,
    getKnowledgeModeLabel,
    shouldSendOnEnter,
} from "../src/js/chat_display_utils";

beforeEach(() => {
    patchTranslations();
});

test("uses Odoo user names to build compact avatar initials", () => {
    expect(getAvatarInitials("Administrator")).toBe("A");
    expect(getAvatarInitials("Li Jianqiang")).toBe("LJ");
    expect(getAvatarInitials("李建强")).toBe("李");
    expect(getAvatarInitials("")).toBe("?");
});

test("formats persisted Odoo UTC message timestamps in the requested timezone", () => {
    patchWithCleanup(localization, { dateFormat: "yyyy-MM-dd", shortTimeFormat: "HH:mm" });
    const utc = formatMessageTimestamp("2026-12-16 07:02:06", "UTC");
    const shanghai = formatMessageTimestamp("2026-12-16 07:02:06", "Asia/Shanghai");
    expect(utc).toBe("2026-12-16 07:02");
    expect(shanghai).toBe("2026-12-16 15:02");
    expect(formatMessageTimestamp(null, "Asia/Shanghai")).toBe("");
});

test("labels knowledge mode as secondary display text", () => {
    expect(getKnowledgeModeLabel("auto")).toBe("Auto");
    expect(getKnowledgeModeLabel("manual")).toBe("Manual");
    expect(getKnowledgeModeLabel("auto_plus_manual")).toBe("Auto + Manual");
    expect(getKnowledgeModeLabel("all")).toBe("All");
});

test("only a plain non-composition Enter is a send shortcut", () => {
    expect(shouldSendOnEnter({ key: "Enter" })).toBe(true);
    expect(shouldSendOnEnter({ key: "Enter", shiftKey: true })).toBe(false);
    expect(shouldSendOnEnter({ key: "Enter", isComposing: true })).toBe(false);
    expect(shouldSendOnEnter({ key: "Enter", keyCode: 229 })).toBe(false);
    expect(shouldSendOnEnter({ key: "a" })).toBe(false);
});

test("hides internal sandbox paths when an attachment card is present", () => {
    expect(getDisplayMessageBody(
        "CMR is ready: [Download](sandbox:/mnt/data/CMR.xlsx)",
        true
    )).toBe("CMR is ready:");
    expect(getDisplayMessageBody(
        "File: `sandbox:/mnt/data/CMR.xlsx`\n\nPlease review it.",
        true
    )).toBe("File:\n\nPlease review it.");
    expect(getDisplayMessageBody("sandbox:/mnt/data/CMR.xlsx", false)).toBe(
        "sandbox:/mnt/data/CMR.xlsx"
    );
});
