/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";

/** 判断 ONLYOFFICE 是否声明可查看该文件扩展名。 */
export function isOnlyofficePreviewable(filename, formats) {
    const extension = String(filename || "").split(".").pop()?.toLowerCase();
    if (!extension || extension === String(filename || "").toLowerCase()) {
        return false;
    }
    const format = (formats || []).find((item) => item.name?.toLowerCase() === extension);
    return Boolean(format?.actions?.includes("view"));
}

/** 返回与 Odoo 标准附件卡片一致的扩展名显示文本。 */
export function getAttachmentExtension(filename) {
    const name = String(filename || "");
    const dot = name.lastIndexOf(".");
    return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).toUpperCase() : "";
}

/** 为私有附件构建现有 ONLYOFFICE 只读预览地址。 */
export function getOnlyofficePreviewUrl(attachment) {
    const contentUrl = `/onlyoffice/file/content/${attachment?.id || 0}`;
    const title = attachment?.name || _t("Attachment");
    return `/onlyoffice/preview?url=${encodeURIComponent(contentUrl)}&title=${encodeURIComponent(title)}`;
}
