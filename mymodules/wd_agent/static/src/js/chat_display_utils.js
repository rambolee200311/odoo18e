/** @odoo-module **/

import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";

// Odoo 统一负责日期时区格式化；消息时间按用户时区显示到分钟。
export function getAvatarInitials(name) {
    const parts = String(name || "").trim().split(/\s+/u).filter(Boolean);
    if (!parts.length) {
        return "?";
    }
    const initials = parts.length > 1
        ? `${Array.from(parts[0])[0]}${Array.from(parts[parts.length - 1])[0]}`
        : Array.from(parts[0])[0];
    return initials.toLocaleUpperCase();
}

export function formatMessageTimestamp(value, timezone) {
    if (!value) {
        return "";
    }
    try {
        const options = { tz: timezone || "default" };
        return formatDateTime(deserializeDateTime(value, options), {
            ...options,
            showSeconds: false,
        });
    } catch {
        return "";
    }
}

export function getKnowledgeModeLabel(mode) {
    return ({
        auto: _t("Auto"),
        manual: _t("Manual"),
        auto_plus_manual: _t("Auto + Manual"),
        all: _t("All"),
    })[mode] || mode || _t("Auto");
}

export function shouldSendOnEnter(event) {
    return event?.key === "Enter"
        && !event.shiftKey
        && !event.isComposing
        && event.keyCode !== 229
        && event.which !== 229;
}

export function getDisplayMessageBody(body, hasAttachments) {
    const text = String(body || "");
    if (!hasAttachments || !text.includes("sandbox:/mnt/data/")) {
        return text;
    }

    let display = text.replace(
        /\[[^\]]*\]\(\s*sandbox:\/mnt\/data\/[^)\s]+(?:\s+[^)]*)?\)/gi,
        ""
    );
    display = display.replace(/`?sandbox:\/mnt\/data\/[^\s<>)\]]+`?/gi, "");
    return display
        .replace(/[ \t]+\n/g, "\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
}
