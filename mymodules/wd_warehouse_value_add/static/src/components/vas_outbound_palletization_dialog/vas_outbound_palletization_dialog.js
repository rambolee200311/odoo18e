/** @odoo-module **/

import { Component, onMounted, onPatched, onWillUnmount, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";

const MAX_QUEUED_BARCODES = 20;
const PALLETIZATION_RESULT_MESSAGE_DURATION_MS = 4000;

export class VasOutboundPalletizationDialog extends Component {
    static template = "wd_warehouse_value_add.VasOutboundPalletizationDialog";
    static props = {
        mode: String,
        orderId: Number,
        onClose: Function,
        onOrderUpdated: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.barcodeInputRef = useRef("palletizationBarcodeInput");
        this._isDestroyed = false;
        this._pendingBarcodes = [];
        this._isDrainingBarcodeQueue = false;
        this._palletizationResultMessageTimer = null;
        this.state = useState({
            palletizationId: null,
            palletizationResult: null,
            palletizationLastActionMethod: "",
            palletizationResultMessageVisible: false,
            palletizationModalOpen: this.props.mode === "manage",
            createPalletModalOpen: this.props.mode === "create",
            palletCount: 1,
            palletizationInput: "",
            palletizationEditLineId: null,
            palletizationEditQuantity: 0,
            allocationPalletsExpanded: {},
            unassignedExpanded: false,
            busy: false,
            loading: this.props.mode === "manage",
            errorMessage: "",
            scanErrorMessage: "",
        });
        this._lastRenderedPalletizationStep = this.palletizationNextStep;
        this._lastRenderedMessageVisibility = this.state.palletizationResultMessageVisible;

        this._boundBarcodeInput = this._onBarcodeInput.bind(this);
        this._boundBarcodeKeydown = this._onBarcodeKeydown.bind(this);
        this._boundWindowFocus = this._onWindowFocus.bind(this);
        this._boundVisibilityChange = this._onDocumentVisibilityChange.bind(this);

        onMounted(() => {
            const input = this.barcodeInputRef.el;
            if (input) {
                input.addEventListener("input", this._boundBarcodeInput);
                input.addEventListener("keydown", this._boundBarcodeKeydown);
            }
            window.addEventListener("focus", this._boundWindowFocus);
            document.addEventListener("visibilitychange", this._boundVisibilityChange);
            this._reconcileFocus();
            if (this.props.mode === "manage") {
                this.startOutboundPalletization();
            }
        });

        onPatched(() => {
            const step = this.palletizationNextStep;
            const messageVisible = this.state.palletizationResultMessageVisible;
            const needsFocusCheck = step !== this._lastRenderedPalletizationStep ||
                messageVisible !== this._lastRenderedMessageVisibility;
            this._lastRenderedPalletizationStep = step;
            this._lastRenderedMessageVisibility = messageVisible;
            if (needsFocusCheck && this.state.palletizationModalOpen && this.isPalletizationBarcodeStep) {
                this._reconcileFocus();
            }
        });

        onWillUnmount(() => {
            this._isDestroyed = true;
            this._clearPalletizationResultMessageTimer();
            const input = this.barcodeInputRef.el;
            if (input) {
                input.removeEventListener("input", this._boundBarcodeInput);
                input.removeEventListener("keydown", this._boundBarcodeKeydown);
            }
            window.removeEventListener("focus", this._boundWindowFocus);
            document.removeEventListener("visibilitychange", this._boundVisibilityChange);
        });
    }

    get palletizationScanState() {
        return this.state.palletizationResult?.scan_state || {};
    }

    get palletizationCurrent() {
        return this.state.palletizationResult?.current || {};
    }

    get palletizationNextStep() {
        return this.state.palletizationResult?.next_step || "scan_destination";
    }

    get isPalletizationBarcodeStep() {
        return ["scan_destination_or_direct_outbound", "scan_destination", "scan_source", "scan_product", "scan_lot", "scan_serial"].includes(
            this.palletizationNextStep
        );
    }

    get isPalletizationQuantityStep() {
        return this.palletizationNextStep === "input_quantity";
    }

    get palletizationPrompt() {
        return {
            scan_destination_or_direct_outbound: _t("Scan a destination pallet, source pallet, or loose product."),
            scan_destination: _t("Scan a destination transport pallet."),
            scan_source: _t("Scan a source pallet or loose product."),
            scan_product: _t("Scan a product from the selected source."),
            scan_lot: _t("Scan a lot number."),
            scan_serial: _t("Scan a serial number."),
            input_quantity: _t("Enter the quantity to assign."),
            choose_whole_handling: _t("Choose how to handle this whole pallet."),
            validate: _t("All picked goods are assigned. Validate palletization."),
            validated: _t("Palletization is validated."),
        }[this.palletizationNextStep] || _t("Continue palletization.");
    }

    get showPalletizationResultMessage() {
        return Boolean(
            this.state.palletizationLastActionMethod &&
            this.state.palletizationResultMessageVisible &&
            this.state.palletizationResult?.success &&
            this.state.palletizationResult?.message
        );
    }

    get palletizationIsValidated() {
        return this.palletizationScanState.palletization?.state === "validated";
    }

    get currentAllocationPallets() {
        const scanState = this.palletizationScanState;
        const pallets = (scanState.transport_pallets || []).map((pallet) => ({ ...pallet }));
        const current = this.palletizationCurrent;
        const pendingSteps = ["choose_whole_handling", "scan_product", "scan_lot", "scan_serial", "input_quantity"];
        const sourcePackageId = current.source_package_id || false;
        const currentProduct = scanState.current_product;

        if (
            !pendingSteps.includes(this.palletizationNextStep) ||
            !current.destination_package_id ||
            (!sourcePackageId && !currentProduct?.id)
        ) {
            return pallets;
        }

        const destinationPallet = pallets.find(
            (pallet) => String(pallet.id) === String(current.destination_package_id)
        );
        if (!destinationPallet) {
            return pallets;
        }

        const actualSourceGroup = (destinationPallet.source_pallets || []).find(
            (sourcePallet) => String(sourcePallet.source_package_id || false) === String(sourcePackageId)
        );
        const actualProductLines = actualSourceGroup?.product_lines || [];
        const hasActualCurrentProduct = currentProduct?.id
            ? actualProductLines.some(
                  (productLine) => String(productLine.product_id) === String(currentProduct.id)
              )
            : actualProductLines.length > 0;
        if (hasActualCurrentProduct) {
            return pallets;
        }

        const currentSource = scanState.current_source_pallet;
        destinationPallet.pending_scan = {
            source_pallet_name: currentSource?.name || (sourcePackageId ? String(sourcePackageId) : "Loose Goods"),
            source_barcode: currentSource?.barcode || false,
            product_name: currentProduct?.name || false,
            lot_name: scanState.current_lot?.name || false,
        };
        return pallets;
    }

    getPalletProductLineCount(pallet) {
        return (pallet?.source_pallets || []).reduce(
            (count, sourcePallet) => count + (sourcePallet.product_lines || []).length,
            0
        );
    }

    _onBarcodeInput(event) {
        const input = event.target;
        if (!input || !this.state.palletizationModalOpen || !this.isPalletizationBarcodeStep) {
            return;
        }
        const value = input.value || "";
        if (
            event.inputType === "insertLineFeed" ||
            event.inputType === "insertLineBreak" ||
            value.includes("\n") ||
            value.includes("\r")
        ) {
            this._consumeBarcode(input);
        }
    }

    _onBarcodeKeydown(event) {
        if (event.key !== "Enter" && event.code !== "NumpadEnter" && event.keyCode !== 13) {
            return;
        }
        event.preventDefault();
        const input = event.target;
        if (this.state.palletizationModalOpen && this.isPalletizationBarcodeStep) {
            this._consumeBarcode(input);
        } else if (input) {
            input.value = "";
        }
    }

    _onWindowFocus() {
        this._reconcileFocus();
    }

    _onDocumentVisibilityChange() {
        if (document.visibilityState === "visible") {
            this._reconcileFocus();
        }
    }

    _consumeBarcode(input) {
        const barcode = (input?.value || "").replace(/[\r\n]/g, "").trim();
        if (input) {
            input.value = "";
        }
        if (!barcode) {
            return;
        }
        if (this.state.busy || this._isDrainingBarcodeQueue) {
            if (this._pendingBarcodes.length >= MAX_QUEUED_BARCODES) {
                this.notification.add(_t("Too many scans are queued. Wait for processing to finish before scanning again."), { type: "warning" });
                return;
            }
            this._pendingBarcodes.push(barcode);
            return;
        }
        this.submitPalletizationInput(barcode);
    }

    _reconcileFocus() {
        if (this._isDestroyed) {
            return;
        }
        requestAnimationFrame(() => {
            if (this._isDestroyed || !this.state.palletizationModalOpen) {
                return;
            }
            if (this.state.palletizationEditLineId) {
                const allocationInput = this.el?.querySelector(".o_wd_vas_pallet-allocation-edit-input");
                if (!this.state.busy) {
                    allocationInput?.focus();
                }
            } else if (this.isPalletizationQuantityStep) {
                const quantityInput = this.el?.querySelector(".o_wd_vas_palletization-quantity-input");
                if (!this.state.busy) {
                    quantityInput?.focus();
                }
            } else if (this.isPalletizationBarcodeStep) {
                const input = this.barcodeInputRef.el;
                if (input && !input.disabled) {
                    if (document.activeElement !== input) {
                        input.focus({ preventScroll: true });
                    }
                }
            } else {
                if (document.activeElement === this.barcodeInputRef.el) {
                    this.barcodeInputRef.el?.blur();
                }
            }
        });
    }

    _finishBusyAction() {
        this.state.busy = false;
        this._reconcileFocus();
        void this._drainQueuedBarcodes();
    }

    async _drainQueuedBarcodes() {
        if (
            this._isDestroyed ||
            this._isDrainingBarcodeQueue ||
            this.state.busy ||
            !this.state.palletizationModalOpen ||
            !this._pendingBarcodes.length
        ) {
            return;
        }
        if (!this.state.palletizationId) {
            return;
        }
        if (this.palletizationNextStep === "choose_whole_handling") {
            return;
        }
        if (!this.isPalletizationBarcodeStep) {
            this._pendingBarcodes = [];
            this.notification.add(
                _t("Queued scans were cleared because the current step requires a manual action. Please scan again after completing it."),
                { type: "warning" }
            );
            return;
        }

        this._isDrainingBarcodeQueue = true;
        try {
            while (
                !this._isDestroyed &&
                this.state.palletizationModalOpen &&
                !this.state.busy &&
                this._pendingBarcodes.length &&
                this.isPalletizationBarcodeStep
            ) {
                const barcode = this._pendingBarcodes.shift();
                await this.submitPalletizationInput(barcode);
            }
        } catch (error) {
            this._clearQueuedBarcodes();
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Queued scans could not be processed."), { type: "danger" });
        } finally {
            this._isDrainingBarcodeQueue = false;
            if (this._pendingBarcodes.length && !this.state.busy) {
                void this._drainQueuedBarcodes();
            }
        }
    }

    _clearQueuedBarcodes() {
        if (this._pendingBarcodes.length) {
            this._pendingBarcodes = [];
        }
    }

    async startOutboundPalletization() {
        if (!this.props.orderId || this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.loading = true;
        this.state.errorMessage = "";
        try {
            const result = await this.orm.call(
                "wd.vas.order",
                "action_start_outbound_palletization",
                [[this.props.orderId]]
            );
            await this.refreshPalletizationState(result.palletization_id);
            this.state.unassignedExpanded = false;
        } catch (error) {
            this.state.errorMessage = error.data?.arguments?.[0] || error.message || _t("Palletization could not be started.");
            this.notification.add(this.state.errorMessage, { type: "danger" });
            this._clearQueuedBarcodes();
        } finally {
            this.state.loading = false;
            this._finishBusyAction();
        }
    }

    async confirmCreateTransportPallets() {
        const palletCount = Number(this.state.palletCount);
        if (!Number.isInteger(palletCount) || palletCount <= 0) {
            this.notification.add(_t("Enter a valid transport pallet quantity greater than zero."), { type: "warning" });
            return;
        }
        if (!this.props.orderId || this.state.busy) {
            return;
        }

        this.state.busy = true;
        let closeAfterCreate = false;
        try {
            const started = await this.orm.call(
                "wd.vas.order",
                "action_start_outbound_palletization",
                [[this.props.orderId]]
            );
            await this.orm.call(
                "wd.vas.outbound.palletization",
                "action_create_transport_pallets",
                [[started.palletization_id], palletCount]
            );

            closeAfterCreate = true;
            this.state.palletizationId = started.palletization_id;
            let palletListLoaded = false;
            let workOrderReloaded = false;
            try {
                await this.refreshPalletizationState(started.palletization_id);
                palletListLoaded = true;
            } catch (error) {
                const details = error.data?.arguments?.[0] || error.message;
                this.notification.add(
                    details
                        ? _t("Transport pallets were created, but the pallet list could not be refreshed. Use Enter Palletization to reload it. Details: ") + details
                        : _t("Transport pallets were created, but the pallet list could not be refreshed. Use Enter Palletization to reload it."),
                    { type: "warning" }
                );
            }
            try {
                await this.props.onOrderUpdated();
                workOrderReloaded = true;
            } catch (error) {
                const details = error.data?.arguments?.[0] || error.message;
                this.notification.add(
                    details
                        ? _t("Transport pallets were created and loaded, but the work order view could not be refreshed. Details: ") + details
                        : _t("Transport pallets were created and loaded, but the work order view could not be refreshed."),
                    { type: "warning" }
                );
            }
            if (palletListLoaded && workOrderReloaded) {
                this.notification.add(_t("Transport pallets created and ready for palletization."), { type: "success" });
            }
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Transport pallets could not be created."), { type: "danger" });
        } finally {
            this.state.busy = false;
            if (closeAfterCreate) {
                this._clearQueuedBarcodes();
                this.props.onClose();
            }
        }
    }

    async refreshPalletizationState(palletizationId) {
        const result = await this.orm.call(
            "stock.barcode.lite.scan.service",
            "get_vas_outbound_palletization_scan_state",
            [palletizationId]
        );
        this._clearPalletizationResultMessageTimer();
        this.state.palletizationId = palletizationId;
        this.state.palletizationResult = result;
        this.state.palletizationLastActionMethod = "";
        this.state.palletizationResultMessageVisible = false;
        this.state.palletizationInput = "";
        this.state.palletizationEditLineId = null;
        return result;
    }

    async callPalletizationService(method, args) {
        const result = await this.orm.call("stock.barcode.lite.scan.service", method, args);
        return this.applyPalletizationResult(result, method);
    }

    applyPalletizationResult(result, method) {
        if (this._isDestroyed) {
            return result;
        }
        this._clearPalletizationResultMessageTimer();
        this.state.palletizationResult = result;
        this.state.palletizationLastActionMethod = method;
        this.state.palletizationResultMessageVisible = Boolean(result.success && result.message);
        this.state.palletizationInput = "";
        if (!result.success) {
            this.state.scanErrorMessage = result.message || _t("Palletization action failed.");
        } else {
            this.state.scanErrorMessage = "";
            if (this.state.palletizationResultMessageVisible) {
                const message = result.message;
                this._palletizationResultMessageTimer = window.setTimeout(() => {
                    this._palletizationResultMessageTimer = null;
                    if (!this._isDestroyed && this.state.palletizationResult?.message === message) {
                        this.state.palletizationResultMessageVisible = false;
                    }
                }, PALLETIZATION_RESULT_MESSAGE_DURATION_MS);
            }
        }
        return result;
    }

    _clearPalletizationResultMessageTimer() {
        if (this._palletizationResultMessageTimer !== null) {
            window.clearTimeout(this._palletizationResultMessageTimer);
            this._palletizationResultMessageTimer = null;
        }
    }

    onPalletizationInputKeydown(event) {
        if (event.key === "Enter") {
            event.preventDefault();
            this.submitPalletizationInput();
        }
    }

    async scanPendingDestination(code, palletizationId, current) {
        const sourcePackageId = current.source_package_id || false;
        if (sourcePackageId && this.state.palletizationLastActionMethod === "action_vas_outbound_palletization_group_whole") {
            return this.callPalletizationService(
                "action_vas_outbound_palletization_group_whole",
                [palletizationId, sourcePackageId, code, false]
            );
        }

        const pendingResult = this.state.palletizationResult;
        const pendingBarcode = pendingResult?.barcode || (sourcePackageId
            ? pendingResult?.scan_state?.current_source_pallet?.barcode
            : pendingResult?.scan_state?.current_product?.barcode);
        // Wait for destination validation before showing the next source or product step.
        const destinationResult = await this.orm.call(
            "stock.barcode.lite.scan.service",
            "process_vas_outbound_palletization_destination_scan",
            [code, palletizationId]
        );
        if (this._isDestroyed) {
            return destinationResult;
        }
        if (!destinationResult.success) {
            // Destination validation changes no allocations; keep the pending source for another scan.
            this._clearPalletizationResultMessageTimer();
            this.state.palletizationResultMessageVisible = false;
            this.state.scanErrorMessage = destinationResult.message || _t("Destination pallet was not found.");
            return destinationResult;
        }

        const destinationPackageId = destinationResult.current?.destination_package_id;
        if (!destinationPackageId || !pendingBarcode) {
            this.applyPalletizationResult(destinationResult, "process_vas_outbound_palletization_destination_scan");
            this.notification.add(_t("Destination selected. Scan the source or product again to continue."), { type: "warning" });
            return destinationResult;
        }
        if (sourcePackageId) {
            return this.callPalletizationService(
                "process_vas_outbound_palletization_source_scan",
                [pendingBarcode, palletizationId, destinationPackageId]
            );
        }
        return this.callPalletizationService(
            "process_vas_outbound_palletization_product_scan",
            [pendingBarcode, palletizationId, false, destinationPackageId]
        );
    }

    async submitPalletizationInput(rawValue) {
        const value = typeof rawValue === "string" || typeof rawValue === "number"
            ? rawValue
            : this.state.palletizationInput;
        const code = String(value ?? "").trim();
        const palletizationId = this.state.palletizationId;
        const current = this.palletizationCurrent;
        if (!code || !palletizationId || this.state.busy || this.palletizationIsValidated) {
            return;
        }
        if (this.palletizationNextStep === "choose_whole_handling" || this.palletizationNextStep === "validated") {
            return;
        }

        let method;
        let args;
        switch (this.palletizationNextStep) {
            case "scan_destination_or_direct_outbound":
                method = "process_vas_outbound_palletization_source_scan";
                args = [code, palletizationId, false];
                break;
            case "scan_destination":
                method = "process_vas_outbound_palletization_destination_scan";
                args = [code, palletizationId];
                break;
            case "scan_source":
                method = "process_vas_outbound_palletization_source_scan";
                args = [code, palletizationId, current.destination_package_id || false];
                break;
            case "scan_product":
                method = "process_vas_outbound_palletization_product_scan";
                args = [code, palletizationId, current.source_package_id || false, current.destination_package_id || false];
                break;
            case "scan_lot":
            case "scan_serial":
                method = "process_vas_outbound_palletization_lot_scan";
                args = [code, palletizationId, current.source_package_id || false, current.product_id || false, current.destination_package_id || false];
                break;
            case "input_quantity": {
                const quantity = Number(code);
                if (!Number.isFinite(quantity) || quantity <= 0) {
                    this.notification.add(_t("Enter a valid quantity greater than zero."), { type: "warning" });
                    return;
                }
                method = "process_vas_outbound_palletization_quantity";
                args = [palletizationId, current.source_package_id || false, current.product_id || false, current.lot_id || false, quantity, current.destination_package_id || false];
                break;
            }
            default:
                return;
        }

        this.state.busy = true;
        try {
            if (this.palletizationNextStep === "scan_destination" && (current.source_package_id || current.product_id)) {
                await this.scanPendingDestination(code, palletizationId, current);
            } else {
                await this.callPalletizationService(method, args);
            }
        } catch (error) {
            const message = error.data?.arguments?.[0] || error.message || _t("Palletization scan failed.");
            this.state.scanErrorMessage = message;
        } finally {
            this._finishBusyAction();
        }
    }

    async handleWholePallet(handlingType) {
        const palletizationId = this.state.palletizationId;
        const current = this.palletizationCurrent;
        if (!palletizationId || !current.source_package_id || this.state.busy || this.palletizationIsValidated) {
            return;
        }
        const method = handlingType === "direct_outbound"
            ? "action_vas_outbound_palletization_direct"
            : "action_vas_outbound_palletization_group_whole";
        const args = handlingType === "direct_outbound"
            ? [palletizationId, current.source_package_id, current.destination_package_id || false]
            : [palletizationId, current.source_package_id, false, current.destination_package_id || false];
        this.state.busy = true;
        try {
            await this.callPalletizationService(method, args);
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Whole pallet could not be assigned."), { type: "danger" });
        } finally {
            this._finishBusyAction();
        }
    }

    startAllocationEdit(allocation, productTracking) {
        if (this.state.busy || this.palletizationIsValidated || productTracking === "serial") {
            return;
        }
        this.state.palletizationEditLineId = allocation.id;
        this.state.palletizationEditQuantity = allocation.quantity;
        this._reconcileFocus();
    }

    cancelAllocationEdit() {
        this.state.palletizationEditLineId = null;
        this._reconcileFocus();
    }

    async saveAllocationEdit(pallet, allocation, productTracking) {
        if (productTracking === "serial") {
            return;
        }
        const quantity = Number(this.state.palletizationEditQuantity);
        if (!Number.isFinite(quantity) || quantity <= 0) {
            this.notification.add(_t("Enter a valid quantity greater than zero."), { type: "warning" });
            return;
        }
        const handlingType = allocation.handling_type;
        this.state.busy = true;
        try {
            const result = await this.callPalletizationService(
                "update_vas_outbound_palletization_line",
                [this.state.palletizationId, allocation.id, quantity, handlingType, false, pallet.id]
            );
            if (result.success) {
                this.state.palletizationEditLineId = null;
            }
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Allocation could not be updated."), { type: "danger" });
        } finally {
            this._finishBusyAction();
        }
    }

    async removeAllocation(pallet, allocation) {
        if (this.state.busy || this.palletizationIsValidated) {
            return;
        }
        this.state.busy = true;
        try {
            await this.callPalletizationService(
                "remove_vas_outbound_palletization_allocations",
                [this.state.palletizationId, pallet.id, [allocation.id]]
            );
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Allocation could not be removed."), { type: "danger" });
        } finally {
            this._finishBusyAction();
        }
    }

    async validatePalletization() {
        if (!this.state.palletizationId || this.state.busy || this.palletizationIsValidated) {
            return;
        }
        this.state.busy = true;
        try {
            await this.callPalletizationService(
                "action_validate_vas_outbound_palletization",
                [this.state.palletizationId]
            );
        } catch (error) {
            this.notification.add(error.data?.arguments?.[0] || error.message || _t("Palletization could not be validated."), { type: "danger" });
        } finally {
            this._finishBusyAction();
        }
    }

    closeDialog() {
        if (!this.state.busy) {
            this._clearQueuedBarcodes();
            this.props.onClose();
        }
    }

    toggleUnassignedGoods() {
        this.state.unassignedExpanded = !this.state.unassignedExpanded;
    }

    isAllocationPalletExpanded(palletId) {
        return Boolean(this.state.allocationPalletsExpanded[palletId]);
    }

    toggleAllocationPallet(palletId) {
        this.state.allocationPalletsExpanded[palletId] = !this.isAllocationPalletExpanded(palletId);
    }

    dismissScanError() {
        this.state.scanErrorMessage = "";
    }
}
