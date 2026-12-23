import { expect, test } from "@odoo/hoot";
import { getCreateSkillOutcome, openPersistedSkillDraft } from "../src/js/create_skill_ui_utils";

const persistedDraftAction = {
    type: "ir.actions.act_window",
    res_model: "wd.agent.knowledge.document",
    res_id: 1644,
};

test("a committed Skill Draft takes precedence over a later stream status", () => {
    expect(getCreateSkillOutcome("completed", persistedDraftAction)).toBe("persisted");
    expect(getCreateSkillOutcome(null, persistedDraftAction)).toBe("persisted");
    expect(getCreateSkillOutcome("failed", persistedDraftAction)).toBe("persisted");
});

test("backend failure and missing persistence confirmation remain distinct", () => {
    expect(getCreateSkillOutcome("failed", null)).toBe("failed");
    expect(getCreateSkillOutcome("incomplete", null)).toBe("incomplete");
    expect(getCreateSkillOutcome("completed", null)).toBe("missing_draft");
    expect(getCreateSkillOutcome(null, null)).toBe("unconfirmed");
});

test("opening a committed Draft failure reports that it was created", async () => {
    const messages = [];
    const opened = await openPersistedSkillDraft(
        persistedDraftAction,
        async () => { throw new Error("window action unavailable"); },
        (message, type) => messages.push({ message, type })
    );

    expect(opened).toBe(false);
    expect(messages.length).toBe(1);
    expect(messages[0].type).toBe("warning");
    expect(messages[0].message).toBe("The Skill Draft was created, but its form could not be opened. Find it in the Knowledge Catalog or My Skills.");
});
