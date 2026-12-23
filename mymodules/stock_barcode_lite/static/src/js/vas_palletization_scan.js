/** @odoo-module **/

import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { BaseBarcodePage } from "@wd_barcode_lite_core/js/base_barcode_page";

export class VasPalletizationScan extends BaseBarcodePage {
    static props = { ...standardActionServiceProps };
    static template = "stock_barcode_lite.VasPalletizationScanPage";

    get stepHint() {
        return _t("Scan the outbound order barcode to open its palletization record.");
    }

    async onBarcodeScanned(barcode) {
        if (!barcode || this.state.loading || this._isProcessing) {
            return;
        }

        this._isProcessing = true;
        this.state.loading = true;
        this.showMessage(_t("Looking up the outbound order..."), "info");

        try {
            const result = await this.orm.call(
                "wd.vas.order",
                "action_start_outbound_palletization_by_barcode",
                [barcode]
            );
            if (this._isDestroyed) {
                return;
            }

            const vasOrderId = Number(result?.vas_order_id);
            const palletizationId = Number(result?.palletization_id);
            if (
                !result?.success ||
                result.next_action !== "open_palletization" ||
                !Number.isInteger(vasOrderId) ||
                vasOrderId <= 0 ||
                !Number.isInteger(palletizationId) ||
                palletizationId <= 0
            ) {
                this.showMessage(
                    result?.message || _t("The palletization record could not be opened."),
                    "warning"
                );
                return;
            }

            await this.action.doAction({
                type: "ir.actions.client",
                tag: "wd_warehouse_value_add.pda",
                context: {
                    ...(this.props.action.context || {}),
                    vas_order_id: vasOrderId,
                    auto_open_palletization_dialog: true,
                    palletization_id: palletizationId,
                },
            });
        } catch (error) {
            if (!this._isDestroyed) {
                this.showMessage(this.formatError(error), "danger");
                this._flashScreen([200, 100, 100], true);
            }
        } finally {
            this._isProcessing = false;
            if (!this._isDestroyed) {
                this.state.loading = false;
                this._focusBarcodeInput();
            }
        }
    }

    exit() {
        return this.action.doAction("wd_warehouse_value_add.action_vas_dashboard");
    }
}

registry.category("actions").add("stock_barcode_lite.vas_palletization_scan", VasPalletizationScan);
