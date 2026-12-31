/** @odoo-module **/

import BarcodePickingModel from "@stock_barcode/models/barcode_picking_model";
import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";

patch(BarcodePickingModel.prototype, {
    // 限制出库，当前无用
    async _processLocationSource(barcodeData) {
        const accepted = barcodeData.location &&
            (!this._useReservation ||
                this._isSublocation(barcodeData.location, this._defaultLocation()));

        const result = await super._processLocationSource(...arguments);
        if (accepted) this._sourceLocationScanned = true;
        return result;
    },

    // 限制入库
    async _processLocationDestination(barcodeData) {
        const accepted = barcodeData.destLocation &&
            this.config.restrict_scan_dest_location !== "no" &&
            (!this._useReservation ||
                this._isSublocation(barcodeData.destLocation, this._defaultDestLocation()));

        const result = await super._processLocationDestination(...arguments);
        if (accepted) this._destLocationScanned = true;
        return result;
    },

    async validate(...args) {
        const type = this.record.picking_type_code;
        const missingLocation = type === "incoming" && !this._destLocationScanned;

        if (missingLocation) {
            const message = _t("Please scan the location first, then verify.");
            this.notificationCache.delete(message);
            return this.notification(message, { type: "danger" });
        }
        return super.validate(...args);
    },
});