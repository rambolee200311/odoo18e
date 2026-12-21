/** @odoo-module **/

import { Component, onMounted, onPatched, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const OPERATIONS = {
    incoming: { label: _t("入库收货"), icon: "fa-sign-in" },
    outgoing: { label: _t("出库发货"), icon: "fa-sign-out" },
    internal: { label: _t("内部调拨"), icon: "fa-arrows-alt" },
};

export class StockBarcodeBasicAction extends Component {
    static template = "stock_barcode_basic.ScanAction";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.barcodeInputRef = useRef("barcodeInput");
        this.state = useState({
            operation: false,
            loading: false,
            message: "",
            messageType: "info",
        });
        this._isDestroyed = false;
        this._boundInput = this._onInput.bind(this);
        this._boundKeydown = this._onKeydown.bind(this);

        onMounted(() => {
            const input = this.barcodeInputRef.el;
            if (input) {
                input.addEventListener("input", this._boundInput);
                input.addEventListener("keydown", this._boundKeydown);
            }
        });
        onPatched(() => {
            if (this.state.operation && !this.state.loading) {
                this._focusInput();
            }
        });
        onWillUnmount(() => {
            this._isDestroyed = true;
            const input = this.barcodeInputRef.el;
            if (input) {
                input.removeEventListener("input", this._boundInput);
                input.removeEventListener("keydown", this._boundKeydown);
            }
        });
    }

    get operationLabel() {
        return this.state.operation ? OPERATIONS[this.state.operation].label : "";
    }

    startOperation(operation) {
        if (!OPERATIONS[operation]) {
            return;
        }
        this.state.operation = operation;
        this.state.message = _t("请扫描对应的调拨单条码。");
        this.state.messageType = "info";
        this._focusInput();
    }

    chooseAnotherOperation() {
        this.state.operation = false;
        this.state.message = "";
    }

    _onInput(event) {
        const input = event.target;
        const value = input?.value || "";
        if (value.includes("\n") || value.includes("\r")) {
            this._consumeBarcode(input);
        }
    }

    _onKeydown(event) {
        if (event.key === "Enter") {
            event.preventDefault();
            this._consumeBarcode(event.target);
        }
    }

    _consumeBarcode(input) {
        const barcode = (input?.value || "").replace(/[\r\n]/g, "").trim();
        if (input) {
            input.value = "";
        }
        if (barcode) {
            this._openPicking(barcode);
        }
    }

    async _openPicking(barcode) {
        if (this.state.loading || !this.state.operation) {
            return;
        }
        this.state.loading = true;
        this.state.message = _t("正在查找调拨单…");
        this.state.messageType = "info";
        try {
            const action = await this.orm.call(
                "stock.barcode.basic.scan.service",
                "open_picking_by_barcode",
                [barcode, this.state.operation]
            );
            if (!this._isDestroyed && action) {
                await this.action.doAction(action);
            }
        } catch (error) {
            if (!this._isDestroyed) {
                this.state.message =
                    error?.data?.arguments?.[0] ||
                    error?.data?.message?.replace(/^odoo\.exceptions\.[^:]+:\s*/, "") ||
                    error?.message ||
                    _t("无法打开调拨单。");
                this.state.messageType = "danger";
            }
        } finally {
            if (!this._isDestroyed) {
                this.state.loading = false;
                this._focusInput();
            }
        }
    }

    _focusInput() {
        if (this._isDestroyed) {
            return;
        }
        const input = this.barcodeInputRef.el;
        if (input) {
            input.value = "";
            input.focus();
        }
    }
}

registry.category("actions").add("stock_barcode_basic.scan_action", StockBarcodeBasicAction);
