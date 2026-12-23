import { _t } from "@web/core/l10n/translation";

/** 区分 Create Skill 的持久化结果与界面跳转结果。 */
export function getCreateSkillOutcome(status, draftAction) {
    // 控制器仅在文档和版本提交后发送 skill_draft。
    if (draftAction && typeof draftAction === "object") return "persisted";
    if (status === "completed") return "missing_draft";
    if (status === "failed" || status === "incomplete") return status;
    return "unconfirmed";
}

/** 打开已提交的 Draft；跳转失败不得被误报为创建失败。 */
export async function openPersistedSkillDraft(draftAction, openAction, notify) {
    try {
        await openAction(draftAction);
        return true;
    } catch {
        notify(_t("The Skill Draft was created, but its form could not be opened. Find it in the Knowledge Catalog or My Skills."), "warning");
        return false;
    }
}
