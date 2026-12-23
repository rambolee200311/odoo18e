/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { AttachmentList } from "@mail/core/common/attachment_list";
import { user } from "@web/core/user";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { getAttachmentExtension, getOnlyofficePreviewUrl, isOnlyofficePreviewable } from "./attachment_preview_utils";
import { getCreateSkillOutcome, openPersistedSkillDraft } from "./create_skill_ui_utils";
import {
    formatMessageTimestamp,
    getAvatarInitials,
    getDisplayMessageBody,
    getKnowledgeModeLabel,
    shouldSendOnEnter,
} from "./chat_display_utils";

class WdAgentAttachmentList extends AttachmentList {
    static props = ["attachments", "unlinkAttachment", "imagesHeight", "messageSearch?", "onlyofficeFormats"];

    get showDelete() {
        return false;
    }

    onlyofficeCanOpen(attachment) {
        return isOnlyofficePreviewable(attachment?.name, this.props.onlyofficeFormats);
    }

    openOnlyoffice(attachment) {
        window.open(getOnlyofficePreviewUrl(attachment), "_blank", "noopener,noreferrer");
    }
}

export class WdAgentAction extends Component {
    static template = "wd_agent.WdAgentAction";
    static props = ["*"];
    static components = { AttachmentList: WdAgentAttachmentList };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        this.currentUser = user;
        this.state = useState({
            threads: [], messages: [], activeThreadId: null, text: "", files: [],
            loading: true, busy: false, operation: null, liveText: "", toolEvents: [],
            pendingSkillAction: null,
            deliveryUnconfirmed: false,
            knowledgeMode: "auto", knowledgeDocuments: [], knowledgeSelectionIds: [],
            editingThreadName: false, threadNameDraft: "",
            onlyofficeFormats: [],
            userAvatarFailed: false,
            canManagePublicSkills: false,
            publicSkills: [],
            regenerateSkillDocumentId: "",
        });
        this.contextSnapshot = this._captureBusinessContext(this.props.action || {});
        this.pendingDeliveryCheck = null;
        onWillStart(async () => {
            await this._loadOnlyofficeFormats();
            await this._loadKnowledgeDocuments();
            await this._loadPublicSkillGenerationOptions();
            await this._loadThreads();
        });
    }

    get currentUserAvatarUrl() {
        return this.currentUser.partnerId
            ? `/web/image/res.partner/${this.currentUser.partnerId}/avatar_128?unique=${encodeURIComponent(this.currentUser.writeDate || "")}`
            : null;
    }

    get currentUserInitials() {
        return getAvatarInitials(this.currentUser.name || this.currentUser.login);
    }

    get currentUserDisplayName() {
        return this.currentUser.name || this.currentUser.login || _t("User");
    }

    get activeThreadTitle() {
        return this.activeThread?.name || _t("New conversation");
    }

    get operationLabel() {
        return this.state.operation === "create_skill" ? _t("Creating Skill…") : _t("Working…");
    }

    onUserAvatarError() {
        this.state.userAvatarFailed = true;
    }

    messageTimestamp(value) {
        return formatMessageTimestamp(value, this.currentUser.tz);
    }

    messageDateTime(value) {
        return value ? `${value.replace(" ", "T")}Z` : undefined;
    }

    knowledgeModeLabel(mode) {
        return getKnowledgeModeLabel(mode);
    }

    async _loadOnlyofficeFormats() {
        try {
            const response = await fetch("/onlyoffice_odoo/static/assets/document_formats/onlyoffice-docs-formats.json");
            if (response.ok) this.state.onlyofficeFormats = await response.json();
        } catch {
            this.state.onlyofficeFormats = [];
        }
    }

    async _loadKnowledgeDocuments() {
        try {
            this.state.knowledgeDocuments = await this.orm.searchRead(
                "wd.agent.knowledge.document",
                [["active", "=", true], ["current_published_version_id", "!=", false], ["kind", "=", "skill"]],
                ["display_name", "name", "kind", "visibility", "owner_id"],
                { order: "kind, name, id", limit: 200 }
            );
        } catch {
            this.state.knowledgeDocuments = [];
            this.notification.add(_t("Unable to load available Business Skills."), { type: "warning" });
        }
    }

    async _loadPublicSkillGenerationOptions() {
        try {
            const options = await this.orm.call(
                "wd.agent.knowledge.document", "public_skill_generation_options", []
            );
            this.state.canManagePublicSkills = Boolean(options?.can_manage_public);
            this.state.publicSkills = options?.public_skills || [];
        } catch {
            this.state.canManagePublicSkills = false;
            this.state.publicSkills = [];
        }
    }

    get mySkills() {
        return this.state.knowledgeDocuments.filter(
            (document) => document.visibility === "private" && document.owner_id?.[0] === user.userId
        );
    }

    get sharedSkills() {
        return this.state.knowledgeDocuments.filter(
            (document) => document.visibility === "private" && document.owner_id?.[0] !== user.userId
        );
    }

    get publicSkills() {
        return this.state.knowledgeDocuments.filter((document) => document.visibility === "public");
    }

    _captureBusinessContext(action) {
        const ctx = action.context || {};
        const params = action.params || {};
        const result = {};
        const model = ctx.active_model || params.active_model;
        const id = ctx.active_id || params.active_id;
        const ids = ctx.active_ids || params.active_ids;
        if (typeof model === "string") result.active_model = model;
        if (Number.isInteger(id) && id > 0) result.active_id = id;
        if (Array.isArray(ids)) result.active_ids = ids.filter((value) => Number.isInteger(value) && value > 0).slice(0, 200);
        if (Array.isArray(ctx.domain)) result.domain = ctx.domain;
        return result;
    }

    async _loadThreads() {
        this.state.loading = true;
        try {
            this.state.threads = await this.orm.searchRead(
                "wd.agent.thread", [["active", "=", true]], ["name", "write_date", "company_id"],
                { order: "write_date desc, id desc", limit: 100 }
            );
            if (!this.state.activeThreadId && this.state.threads.length) {
                await this.selectThread(this.state.threads[0].id);
            }
        } catch (error) {
            this.notification.add(_t("Unable to load Agent conversations."), { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    async createThread() {
        const [threadId] = await this.orm.create("wd.agent.thread", [{ name: _t("New Agent Thread") }]);
        this.state.activeThreadId = threadId;
        this.state.messages = [];
        await this._loadThreads();
        this.state.activeThreadId = threadId;
    }

    async selectThread(threadId) {
        this.state.activeThreadId = threadId;
        this.state.editingThreadName = false;
        const messages = await this.orm.searchRead(
            "wd.agent.message", [["thread_id", "=", threadId]],
            ["role", "body", "create_date", "attachment_ids", "model_id", "action_url", "knowledge_mode", "knowledge_selection_ids"],
            { order: "id asc", limit: 500 }
        );
        const ids = [...new Set(messages.flatMap((message) => message.attachment_ids || []))];
        const attachments = ids.length ? await this.orm.searchRead(
            "ir.attachment", [["id", "in", ids]], ["name", "mimetype"]
        ) : [];
        const byId = Object.fromEntries(attachments.map((attachment) => [attachment.id, attachment]));
        this.state.messages = messages.map((message) => {
            const messageAttachments = (message.attachment_ids || []).map((id) => {
                const attachment = byId[id];
                if (!attachment?.name) return null;
                const mimetype = attachment.mimetype || "application/octet-stream";
                const isImage = mimetype.startsWith("image/");
                return {
                    ...attachment,
                    filename: attachment.name,
                    extension: getAttachmentExtension(attachment.name).toLowerCase(),
                    type: "binary",
                    uploading: false,
                    isImage,
                    isViewable: isImage || mimetype === "application/pdf" || mimetype.startsWith("text/"),
                    isDeletable: false,
                    urlRoute: `/web/content/${id}`,
                    urlQueryParams: {},
                    downloadUrl: `/web/content/${id}?download=true`,
                };
            }).filter(Boolean);
            return {
                ...message,
                attachments: messageAttachments,
                displayBody: getDisplayMessageBody(message.body, messageAttachments.length > 0),
            };
        });
        const latestUserMessage = [...messages].reverse().find((message) => message.role === "user");
        this.state.knowledgeMode = latestUserMessage?.knowledge_mode || "auto";
        const availableSkillIds = new Set(this.state.knowledgeDocuments.map((document) => document.id));
        this.state.knowledgeSelectionIds = (latestUserMessage?.knowledge_selection_ids || [])
            .filter((documentId) => availableSkillIds.has(documentId));
    }

    startThreadRename() {
        if (!this.activeThread) return;
        this.state.threadNameDraft = this.activeThread.name || "";
        this.state.editingThreadName = true;
    }

    onThreadNameInput(ev) {
        this.state.threadNameDraft = ev.target.value;
    }

    onThreadNameKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.saveThreadName();
        } else if (ev.key === "Escape") {
            this.state.editingThreadName = false;
        }
    }

    async saveThreadName() {
        const threadId = this.state.activeThreadId;
        const name = this.state.threadNameDraft.trim();
        if (!threadId || !name) {
            this.notification.add(_t("Thread name cannot be empty."), { type: "warning" });
            return;
        }
        try {
            await this.orm.write("wd.agent.thread", [threadId], { name });
            const thread = this.state.threads.find((item) => item.id === threadId);
            if (thread) thread.name = name;
            this.state.editingThreadName = false;
            this.notification.add(_t("Thread name updated."), { type: "success" });
        } catch {
            this.notification.add(_t("Unable to update the Thread name."), { type: "danger" });
        }
    }

    onTextInput(ev) {
        this.state.text = ev.target.value;
    }

    onComposerKeydown(ev) {
        if (!shouldSendOnEnter(ev)) {
            return;
        }
        ev.preventDefault();
        void this.sendMessage(ev);
    }

    onFileChange(ev) {
        this.state.files = Array.from(ev.target.files || []);
    }

    onKnowledgeModeChange(ev) {
        this.state.knowledgeMode = ev.target.value;
    }

    onKnowledgeSelectionChange(documentId, ev) {
        const ids = new Set(this.state.knowledgeSelectionIds);
        if (ev.target.checked) ids.add(documentId);
        else ids.delete(documentId);
        this.state.knowledgeSelectionIds = [...ids];
    }

    get showsManualKnowledgeSelection() {
        return ["manual", "auto_plus_manual"].includes(this.state.knowledgeMode);
    }

    removeFile(index) {
        this.state.files.splice(index, 1);
    }

    async sendMessage(ev) {
        ev?.preventDefault?.();
        if (this.state.busy || (!this.state.text.trim() && !this.state.files.length)) return;
        const sentText = this.state.text.trim();
        const sentFiles = [...this.state.files];
        let threadId = this.state.activeThreadId;
        let acceptedMessageId = null;
        let baselineMessageIds = new Set();
        this.state.busy = true;
        this.state.operation = "send";
        this.state.liveText = "";
        this.state.toolEvents = [];
        try {
            if (!this.state.activeThreadId) await this.createThread();
            threadId = this.state.activeThreadId;
            const selectedKnowledgeMode = this.state.knowledgeMode;
            const selectedKnowledgeIds = [...this.state.knowledgeSelectionIds];
            await this.selectThread(threadId);
            this.state.knowledgeMode = selectedKnowledgeMode;
            this.state.knowledgeSelectionIds = selectedKnowledgeIds;
            baselineMessageIds = new Set(this.state.messages.map((message) => message.id));
            const form = new FormData();
            form.append("csrf_token", odoo.csrf_token);
            form.append("thread_id", String(this.state.activeThreadId));
            form.append("message", sentText);
            form.append("knowledge_mode", this.state.knowledgeMode);
            form.append("knowledge_selection_ids", JSON.stringify(this.state.knowledgeSelectionIds));
            form.append("business_context", JSON.stringify(this.contextSnapshot));
            for (const file of sentFiles) form.append("files", file, file.name);

            this.state.text = "";
            this.state.files = [];
            const response = await fetch("/wd_agent/send", {
                method: "POST", body: form, credentials: "same-origin",
            });
            if (!response.ok || !response.body) throw new Error("send_failed");
            const resultStatus = await this._readSse(response.body, async (accepted) => {
                // 服务端仅在用户消息及附件提交后发送 accepted，再按真实消息 ID 重新载入。
                acceptedMessageId = accepted.message_id;
                await this.selectThread(threadId);
            });
            if (resultStatus === "blocked" && !acceptedMessageId) {
                this.state.text = sentText;
                this.state.files = sentFiles;
            }
            await this._loadThreads();
            await this.selectThread(this.state.activeThreadId);
        } catch {
            // 网络中断不代表服务器回滚；重新读取 Thread，防止重复发送已持久化消息。
            let persisted = Boolean(acceptedMessageId);
            let recheckSucceeded = false;
            if (threadId) {
                try {
                    await this.selectThread(threadId);
                    recheckSucceeded = true;
                    persisted = persisted || this._hasPersistedSubmission(
                        acceptedMessageId, baselineMessageIds, sentText, sentFiles,
                    );
                } catch {
                    // 若核对读取也失败，则保留“送达状态未确认”。
                }
            }
            if (persisted) {
                this.notification.add(_t("Connection interrupted, but the user message was saved and the conversation was reconciled."), { type: "warning" });
            } else {
                this.state.text = sentText;
                this.state.files = sentFiles;
                this.state.deliveryUnconfirmed = true;
                this.pendingDeliveryCheck = {
                    threadId,
                    baselineMessageIds: [...baselineMessageIds],
                    body: sentText,
                    filenames: sentFiles.map((file) => file.name).sort(),
                };
                this.notification.add(
                    recheckSucceeded
                        ? _t("Connection interrupted; message persistence is not yet confirmed. Check the conversation before deciding whether to retry.")
                        : _t("Connection interrupted and the conversation check failed. Recheck the conversation before deciding whether to retry."),
                    { type: "warning" }
                );
            }
        } finally {
            this.state.busy = false;
            this.state.operation = null;
        }
    }

    _hasPersistedSubmission(acceptedMessageId, baselineMessageIds, body, files) {
        const expectedNames = files.map((file) => file.name).sort();
        return this.state.messages.some((message) => {
            if (message.role !== "user") return false;
            if (acceptedMessageId && message.id === acceptedMessageId) return true;
            if (baselineMessageIds.has(message.id) || message.body !== body) return false;
            const names = (message.attachments || []).map((attachment) => attachment.filename).sort();
            return names.length === expectedNames.length
                && names.every((name, index) => name === expectedNames[index]);
        });
    }

    async confirmDeliveryCheck() {
        const pending = this.pendingDeliveryCheck;
        if (!pending?.threadId) return;
        try {
            await this.selectThread(pending.threadId);
            const expectedNames = pending.filenames;
            const persisted = this.state.messages.some((message) => {
                if (message.role !== "user" || message.id <= Math.max(0, ...pending.baselineMessageIds)) {
                    return false;
                }
                const names = (message.attachments || []).map((attachment) => attachment.filename).sort();
                return message.body === pending.body
                    && names.length === expectedNames.length
                    && names.every((name, index) => name === expectedNames[index]);
            });
            if (persisted) {
                if (this.state.text === pending.body) this.state.text = "";
                if (this.state.files.map((file) => file.name).sort().join("\0") === expectedNames.join("\0")) {
                    this.state.files = [];
                }
                this.notification.add(_t("The message was found in the conversation; do not send it again."), { type: "warning" });
            } else {
                this.notification.add(_t("No matching message was found in the current conversation. Resend only if appropriate."), { type: "info" });
            }
            this.state.deliveryUnconfirmed = false;
            this.pendingDeliveryCheck = null;
        } catch {
            this.notification.add(_t("The conversation check is still incomplete. Try again later."), { type: "warning" });
        }
    }

    async createSkill(skillMode = "private", selectedDocumentId = false) {
        if (this.state.busy || !this.state.activeThreadId) return;
        const threadId = this.state.activeThreadId;
        const targetDocumentId = skillMode === "public_draft"
            ? Number(selectedDocumentId) || null
            : null;
        const skillRequest = skillMode === "public_draft" ? (this.state.text || "").trim() : "";
        const form = new FormData();
        form.append("csrf_token", odoo.csrf_token);
        form.append("thread_id", String(this.state.activeThreadId));
        form.append("operation", "create_skill");
        form.append("skill_mode", skillMode);
        if (targetDocumentId) form.append("target_document_id", String(targetDocumentId));
        if (skillRequest) form.append("skill_request", skillRequest);

        this.state.busy = true;
        this.state.operation = "create_skill";
        this.state.liveText = "";
        this.state.toolEvents = [];
        this.state.pendingSkillAction = null;
        try {
            let streamStatus = null;
            try {
                const response = await fetch("/wd_agent/send", {
                    method: "POST", body: form, credentials: "same-origin",
                });
                if (!response.ok || !response.body) throw new Error("create_skill_failed");
                streamStatus = await this._readSse(response.body, async () => {
                    await this.selectThread(threadId);
                });
            } catch {
                // 控制器提交 Draft 并发送事件后，流仍可能中断；
                // skill_draft 事件仅会在数据库提交后发送。
                try {
                    await this.selectThread(threadId);
                } catch {
                    // Thread 无法重新载入时，继续保留未确认状态。
                }
            }

            if (streamStatus === "blocked") return;

            const draftAction = this.state.pendingSkillAction;
            const outcome = getCreateSkillOutcome(streamStatus, draftAction);
            if (outcome === "failed" || outcome === "incomplete") {
                // SSE error 事件已包含后端返回的具体消息。
                return;
            }
            if (outcome === "missing_draft") {
                const message = skillMode === "public_draft"
                    ? _t("The server reported that Create Skill completed, but no saved Draft was confirmed. Check the Knowledge Catalog.")
                    : _t("The server reported that Create Skill completed, but no saved Draft was confirmed. Check My Skills.");
                this.notification.add(message, { type: "warning" });
                return;
            }
            if (outcome === "unconfirmed") {
                this.notification.add(
                    _t("No final Create Skill status was received. Check the Thread and My Skills before deciding whether to retry."),
                    { type: "warning" }
                );
                return;
            }

            try {
                await this._loadThreads();
                await this.selectThread(threadId);
            } catch {
                this.notification.add(
                    skillMode === "public_draft"
                        ? _t("The Public Skill Draft was created, but the conversation could not be refreshed.")
                        : _t("The Private Skill Draft was created, but the conversation could not be refreshed."),
                    { type: "warning" }
                );
            }
            await openPersistedSkillDraft(
                draftAction,
                (action) => this.action.doAction(action),
                (message, type) => this.notification.add(message, { type })
            );
            if (skillRequest && this.state.text.trim() === skillRequest) this.state.text = "";
        } finally {
            this.state.busy = false;
            this.state.operation = null;
            this.state.pendingSkillAction = null;
        }
    }

    async _readSse(body, onAccepted = null) {
        const reader = body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let terminalStatus = null;
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let boundary;
            while ((boundary = buffer.indexOf("\n\n")) >= 0) {
                const chunk = buffer.slice(0, boundary);
                buffer = buffer.slice(boundary + 2);
                const eventName = chunk.match(/^event: (.+)$/m)?.[1];
                const dataLine = chunk.match(/^data: (.+)$/m)?.[1];
                if (!eventName || !dataLine) continue;
                const data = JSON.parse(dataLine);
                if (eventName === "accepted" && onAccepted) await onAccepted(data);
                if (eventName === "text") this.state.liveText += data.delta || "";
                if (eventName === "tool") this.state.toolEvents.push(data);
                if (eventName === "skill_draft") this.state.pendingSkillAction = data.action || null;
                if (eventName === "warning") this.notification.add(data.message || _t("Create Skill notice."), { type: "warning" });
                if (eventName === "error") this.notification.add(data.message || _t("The Agent request failed."), { type: "danger" });
                if (eventName === "done") terminalStatus = data.status || null;
            }
        }
        return terminalStatus;
    }

    async archiveThread(threadId) {
        await this.orm.write("wd.agent.thread", [threadId], { active: false });
        if (this.state.activeThreadId === threadId) {
            this.state.activeThreadId = null;
            this.state.messages = [];
        }
        await this._loadThreads();
    }

    get activeThread() {
        return this.state.threads.find((thread) => thread.id === this.state.activeThreadId);
    }
}

registry.category("actions").add("wd_agent.main", WdAgentAction);
