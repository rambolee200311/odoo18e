/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { user } from "@web/core/user";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { ImagePreviewComponent } from "@wd_attachment_preview/components/image_preview_component";
import { VasOutboundPalletizationDialog } from "@wd_warehouse_value_add/components/vas_outbound_palletization_dialog/vas_outbound_palletization_dialog";

const WAREHOUSE_MODELS = {
    inbound: "world.depot.inbound.order",
    outbound: "world.depot.outbound.order",
    transfer: "world.depot.transfer.order",
};

export class VasPdaAction extends Component {
    static props = { ...standardActionServiceProps };
    static template = "wd_warehouse_value_add.VasPdaAction";
    static components = { ImagePreviewComponent, VasOutboundPalletizationDialog };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        this.user = user;
        this.state = useState({
            order: null,
            orderType: "inbound",
            billno: "",
            warehouseOrder: null,
            operationTypes: [],
            lines: [],
            quantityTime: 1,
            selectedOperationType: "",
            attachmentName: "",
            attachments: [],
            editingLineId: null,
            lineModalOpen: false,
            cancelModalOpen: false,
            cancelReason: "",
            lineDraft: {
                operationTypeId: "",
                quantityTime: 1,
                note: "",
            },
            palletizationDialogMode: null,
            initialPalletizationId: undefined,
            busy: false,
        });
        onWillStart(async () => {
            this.state.operationTypes = await this.orm.searchRead(
                "wd.vas.operation.type",
                [["active", "=", true]],
                ["id", "name", "unit", "warehouse_order_type", "is_outbound_palletization"],
                { order: "sequence, name" }
            );
            const actionContext = this.props.action.context || {};
            const vasOrderId = actionContext.vas_order_id;
            if (vasOrderId) {
                await this.reloadOrder(vasOrderId);
                if (
                    actionContext.auto_open_palletization_dialog &&
                    this.hasOutboundPalletization &&
                    this.isOutboundOrder
                ) {
                    const palletizationId = Number(actionContext.palletization_id);
                    this.state.initialPalletizationId =
                        Number.isInteger(palletizationId) && palletizationId > 0
                            ? palletizationId
                            : undefined;
                    this.state.palletizationDialogMode = "manage";
                }
            }
        });
    }

    get isDraft() {
        return !this.state.order || this.state.order.state === "draft";
    }

    get statusLabel() {
        return {
            draft: _t("Draft"),
            submitted: _t("Submitted"),
            cancelled: _t("Cancelled"),
        }[this.state.order?.state] || _t("New");
    }

    get automaticLabel() {
        return _t("Automatic");
    }

    get hasOutboundPalletization() {
        return this.state.lines.some((line) => line.isOutboundPalletization);
    }

    get isOutboundOrder() {
        return this.state.order?.order_type === "outbound";
    }

    get availableOperationTypes() {
        return (this.state.operationTypes || []).filter((item) => !item.warehouse_order_type || item.warehouse_order_type === this.state.orderType);
    }

    get isLineDraftOutboundPalletization() {
        return (this.state.operationTypes || []).some((item) => item.id === Number(this.state.lineDraft.operationTypeId) && item.is_outbound_palletization);
    }

    async resolveWarehouseOrder(showWarning = true) {
        const billno = this.state.billno.trim();
        if (!billno) {
            this.state.warehouseOrder = null;
            return;
        }
        const records = await this.orm.searchRead(
            WAREHOUSE_MODELS[this.state.orderType],
            [["billno", "=", billno]],
            ["billno", "owner", "warehouse", "project"],
            { limit: 1 }
        );
        this.state.warehouseOrder = records[0] || null;
        if (!this.state.warehouseOrder && showWarning) {
            this.notification.add(_t("Warehouse Order was not found."), { type: "warning" });
        }
    }

    async resolve_and_bind_warehouse_order() {
        if (!this.state.billno.trim()) {
            this.notification.add(_t("Please enter or scan a document number."), { type: "warning" });
            return;
        }
        if (!this.state.order && !(await this.createDraft())) {
            return;
        }
        await this.saveDraft();
    }

    async createDraft(allowUnresolvedDocument = false) {
        const billno = this.state.billno.trim();
        if (billno) {
            await this.resolveWarehouseOrder(!allowUnresolvedDocument);
            if (!this.state.warehouseOrder && !allowUnresolvedDocument) {
                return false;
            }
        } else {
            this.state.warehouseOrder = null;
        }
        const values = {
            order_type: this.state.orderType,
            operator_id: user.userId,
        };
        if (this.state.warehouseOrder) {
            const [warehouseId] = this.state.warehouseOrder.warehouse || [];
            const [projectId] = this.state.warehouseOrder.project || [];
            values.warehouse_order_billno = billno;
            values.warehouse_id = warehouseId;
            values.project_id = projectId || false;
        } else if (billno) {
            values.warehouse_order_billno = billno;
        }
        const [orderId] = await this.orm.create("wd.vas.order", [values]);
        await this.reloadOrder(orderId);
        return true;
    }

    async reloadOrder(orderId = this.state.order?.id) {
        if (!orderId) {
            return;
        }
        const [order] = await this.orm.read(
            "wd.vas.order",
            [orderId],
            ["name", "create_date", "state", "order_type", "operator_id", "warehouse_order_billno", "warehouse_id",
                "inbound_order_id", "outbound_order_id", "transfer_order_id", "attachment_ids"]
        );
        this.state.order = order;
        this.state.orderType = order.order_type || this.state.orderType;
        this.state.billno = order.warehouse_order_billno || this.state.billno;
        const lines = await this.orm.searchRead(
            "wd.vas.order.line",
            [["order_id", "=", order.id]],
            ["id", "operation_type_id", "quantity_time", "unit", "note"],
            { order: "sequence, id" }
        );
        this.state.lines = lines.map((line) => {
            const operationTypeId = line.operation_type_id?.[0];
            const operationTypes = this.availableOperationTypes;
            return {
                ...line,
                operationTypeId: operationTypeId?.toString() || "",
                isOutboundPalletization: operationTypes.some((item) => item.id === operationTypeId && item.is_outbound_palletization),
                operationTypes,
                quantityTime: line.quantity_time,
            };
        });
        this.state.attachments = this.state.order.attachment_ids?.length
            ? await this.orm.read("ir.attachment", this.state.order.attachment_ids, ["id", "name", "mimetype"])
            : [];
    }

    openLineModal() {
        if (!this.isDraft) {
            return;
        }
        this.state.lineDraft = {
            operationTypeId: this.state.selectedOperationType || "",
            quantityTime: this.state.quantityTime || 1,
            note: "",
        };
        this.state.lineModalOpen = true;
    }

    closeLineModal() {
        this.state.lineModalOpen = false;
    }

    async confirmAddLine() {
        const { operationTypeId, quantityTime, note } = this.state.lineDraft;
        if (!operationTypeId) {
            this.notification.add(_t("Please select an operation type."), { type: "warning" });
            return;
        }
        if (!this.state.order) {
            const created = await this.createDraft();
            if (!created) {
                this.notification.add(_t("Please enter and resolve the related document number first."), { type: "warning" });
                return;
            }
        }
        if (!this.state.order || !this.isDraft) {
            return;
        }
        await this.orm.create("wd.vas.order.line", [{
            order_id: this.state.order.id,
            operation_type_id: Number(operationTypeId),
            quantity_time: this.isLineDraftOutboundPalletization ? 0 : Number(quantityTime),
            note,
        }]);
        this.state.lineModalOpen = false;
        await this.reloadOrder();
    }

    async removeLine(lineId) {
        if (!this.isDraft) {
            return;
        }
        await this.orm.unlink("wd.vas.order.line", [lineId]);
        await this.reloadOrder();
        this.state.editingLineId = null;
    }

    startLineEdit(lineId) {
        if (this.isDraft && !this.state.busy) {
            this.state.editingLineId = lineId;
        }
    }

    async cancelLineEdit() {
        if (!this.isDraft || this.state.busy) {
            return;
        }
        this.state.editingLineId = null;
        await this.reloadOrder();
    }

    onLineOperationTypeChange(line, event) {
        const operationType = (line.operationTypes || this.availableOperationTypes).find(
            (item) => item.id === Number(event.target.value)
        );
        line.operationTypeId = event.target.value;
        line.unit = operationType?.unit || "";
        line.isOutboundPalletization = Boolean(operationType?.is_outbound_palletization);
        if (line.isOutboundPalletization) {
            line.quantityTime = 0;
        }
    }

    async updateLine(line) {
        if (!this.isDraft || this.state.busy) {
            return;
        }
        if (!line.operationTypeId) {
            this.notification.add(_t("Please select an operation type."), { type: "warning" });
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.write("wd.vas.order.line", [line.id], {
                operation_type_id: Number(line.operationTypeId),
                quantity_time: line.isOutboundPalletization ? 0 : Number(line.quantityTime),
                note: line.note || "",
            });
            await this.reloadOrder();
            this.state.editingLineId = null;
            this.notification.add(_t("Line updated."), { type: "success" });
        } catch (error) {
            this.notification.add(error.message || _t("Line update failed."), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async saveDraft(showNotification = true) {
        if (!this.state.order || !this.isDraft) {
            return false;
        }
        this.state.busy = true;
        try {
            const billno = this.state.billno.trim();
            await this.resolveWarehouseOrder();
            if (billno && !this.state.warehouseOrder) {
                return false;
            }
            await this.orm.call("wd.vas.order", "action_bind_warehouse_order", [[this.state.order.id], this.state.orderType, billno]);
            await this.reloadOrder();
            if (showNotification) {
                this.notification.add(_t("Draft saved."), { type: "success" });
            }
            return true;
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Draft save failed."), { type: "danger" });
            return false;
        } finally {
            this.state.busy = false;
        }
    }

    async submit() {
        if (!this.state.order || !this.isDraft || this.state.busy) {
            return;
        }
        if (!await this.saveDraft(false)) {
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("wd.vas.order", "action_submit", [[this.state.order.id]]);
            await this.reloadOrder();
            this.notification.add(_t("Submitted."), { type: "success" });
        } catch (error) {
            await this.reloadOrder();
            this.notification.add(
                this.state.order?.state === "submitted"
                    ? _t("The order was submitted. State was refreshed from the server.")
                    : (error.data?.arguments?.[0] || error.message || _t("Submit failed.")),
                { type: this.state.order?.state === "submitted" ? "success" : "danger" }
            );
        } finally {
            this.state.busy = false;
        }
    }

    openPalletizationDialog(mode) {
        if (!this.state.order || !this.hasOutboundPalletization || !this.isOutboundOrder || this.state.busy) {
            return;
        }
        this.state.palletizationDialogMode = mode;
    }

    closePalletizationDialog() {
        this.state.palletizationDialogMode = null;
        this.state.initialPalletizationId = undefined;
    }

    async startOutboundPalletization() {
        if (!this.state.order || !this.hasOutboundPalletization || !this.isOutboundOrder || this.state.busy) {
            return;
        }
        if (this.isDraft && !await this.saveDraft(false)) {
            return;
        }
        this.state.busy = true;
        try {
            const result = await this.orm.call("wd.vas.order", "action_start_outbound_palletization", [[this.state.order.id]]);
            this.notification.add(_t("Palletization is ready: ") + result.palletization_id, { type: "success" });
            await this.reloadOrder();
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Palletization could not be started."), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async openTransportPalletCreateWizard() {
        if (!this.state.order || !this.hasOutboundPalletization || !this.isOutboundOrder || this.state.busy) {
            return;
        }
        if (this.isDraft && !await this.saveDraft(false)) {
            return;
        }
        this.state.busy = true;
        try {
            const action = await this.orm.call("wd.vas.order", "action_open_transport_pallet_create_wizard", [[this.state.order.id]]);
            await this.action.doAction(action);
            await this.reloadOrder();
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Transport pallets could not be created."), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async printTransportPalletLabels() {
        if (!this.state.order || !this.hasOutboundPalletization || !this.isOutboundOrder || this.state.busy) {
            return;
        }
        if (this.isDraft && !await this.saveDraft(false)) {
            return;
        }
        this.state.busy = true;
        try {
            const action = await this.orm.call("wd.vas.order", "action_print_transport_pallet_labels", [[this.state.order.id]]);
            await this.action.doAction(action);
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Transport pallet labels could not be printed."), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async onFileChange(event) {
        const files = [...event.target.files];
        if (!files.length || !this.isDraft) {
            return;
        }
        if (!this.state.order && !(await this.createDraft(true))) {
            return;
        }
        for (const file of files) {
            try {
                const data = await new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = () => resolve(reader.result.split(",", 2)[1]);
                    reader.onerror = reject;
                    reader.readAsDataURL(file);
                });
                const [attachmentId] = await this.orm.create("ir.attachment", [{
                    name: file.name,
                    type: "binary",
                    datas: data,
                    mimetype: file.type || false,
                    res_model: "wd.vas.order",
                    res_id: this.state.order.id,
                }]);
                await this.orm.write("wd.vas.order", [this.state.order.id], {
                    attachment_ids: [[4, attachmentId]],
                });
                this.state.attachmentName = file.name;
            } catch (error) {
                this.notification.add(
                    `${file.name}: ${error.message || _t("Upload failed.")}`,
                    { type: "danger" }
                );
            }
        }
        await this.reloadOrder();
    }

    async removeAttachment(attachmentId) {
        if (!this.isDraft) {
            return;
        }
        try {
            await this.orm.unlink("ir.attachment", [attachmentId]);
            await this.reloadOrder();
        } catch (error) {
            this.notification.add(error.message || _t("Attachment deletion failed."), { type: "danger" });
        }
    }

    newOrder() {
        this.state.order = null;
        this.state.warehouseOrder = null;
        this.state.billno = "";
        this.state.lines = [];
        this.state.editingLineId = null;
        this.state.attachments = [];
        this.state.attachmentName = "";
        this.state.cancelModalOpen = false;
        this.state.cancelReason = "";
        this.state.palletizationDialogMode = null;
    }

    openCancelModal() {
        if (this.state.order?.state !== "draft") {
            return;
        }
        this.state.cancelReason = "";
        this.state.cancelModalOpen = true;
    }

    closeCancelModal() {
        this.state.cancelModalOpen = false;
    }

    async confirmCancel() {
        const reason = this.state.cancelReason.trim();
        if (!reason || !this.state.order || this.state.order.state !== "draft") {
            this.notification.add(_t("Please enter a cancellation reason."), { type: "warning" });
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("wd.vas.order", "action_cancel", [[this.state.order.id], reason]);
            this.state.cancelModalOpen = false;
            await this.reloadOrder();
            this.notification.add(_t("Work order cancelled."), { type: "success" });
        } catch (error) {
            this.notification.add(error.message || _t("Cancellation failed."), { type: "danger" });
            await this.reloadOrder();
        } finally {
            this.state.busy = false;
        }
    }

    goBack() {
        window.history.back();
    }
}

registry.category("actions").add("wd_warehouse_value_add.pda", VasPdaAction);
