/** @odoo-module **/

import { BaseBarcodePage } from "./base_barcode_page";
import { _t } from "@web/core/l10n/translation";
import { AutoWholePalletDialog } from "../components/auto_whole_pallet_dialog/auto_whole_pallet_dialog";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

/**
 * Disassembly Outbound Flow (Backend-driven)
 *
 * 拆托出库：
 * 扫码流程：
 *  ─────────────────────────────────────────────────────────────────────
 *  1. Order   : 扫出库单 picking name
 *  2. Location: 普通拆托单扫描货位；后端允许免扫货位的单据跳过
 *  3. Pallet  : 扫托盘条码 → 判断是整托还是拆托
 *     - 整托: 系统自动填充 → 完成
 *     - 拆托: 继续扫产品条码 → 扫SN/批次 → 完成
 *  ─────────────────────────────────────────────────────────────────────
 *  完成所有托盘后，可确认出库
 *
 * 本页面完全依赖后端接口 process_outgoing_scan_barcode 驱动流程，
 * 前端用 current 延续后续请求上下文，用 scan_state 渲染页面数据。
 */
export class DisassemblyOutboundPage extends BaseBarcodePage {
    static template = "stock_barcode_lite.DisassemblyOutboundPage";
    static props = {...standardActionServiceProps};

    setup() {
        super.setup();
        this.dialogService = useService("dialog");
        this._autoWholePalletDialogOpen = false;
        this._autoWholePalletDialogAction = null;
        this.state.skipLocationStep = false;
        this.state.expandedPalletIds = [];
        this.state.expandedSerialGroupKeys = [];
        this.state.collapsedSerialGroupKeys = [];
        this._resetScanContext();
    }

    _onBarcodeBlur(ev) {
        // 数量输入的手动模式允许数字框持有焦点；扫码计数模式保留扫码框焦点。
        if (this.isScanQuantityStep) {
            this._safeSetTimeout(() => {
                if (this.isScanQuantityStep && this.state.quantityInputMode === "scan") {
                    this._focusBarcodeInput();
                }
            }, 0);
            return;
        }
        super._onBarcodeBlur(ev);
    }

    _reconcileFocus() {
        if (this._isDestroyed || this._autoWholePalletDialogOpen) return;

        requestAnimationFrame(() => {
            if (this._isDestroyed) return;
            if (this.isScanQuantityStep) {
                if (this.state.quantityInputMode === "scan") {
                    this._focusBarcodeInput();
                } else {
                    const qtyInput = this.el?.querySelector('.o_sbl_quantity_panel input[type="number"]');
                    if (qtyInput) qtyInput.focus();
                }
            } else {
                this._focusBarcodeInput();
            }
        });
    }

    // ═══════════════════════════════════════════════════════════════
    // 扫码核心 - 调用后端统一接口
    // ═══════════════════════════════════════════════════════════════

    async onBarcodeScanned(barcode) {
        if (!barcode || this._isProcessing || this._autoWholePalletDialogOpen) {
//            console.log("[DisassemblyOutbound] Skipped - no barcode or still processing");
            return;
        }

        this._isProcessing = true;
        this.state.loading = true;
        let progressBeforeScan = null;

        try {
            if (this.state.nextStep === "validate") {
                this.showMessage(
                    _t("All products scanned. Click Confirm Outbound to complete."),
                    "info"
                );
                this._focusBarcodeInput();
                return;
            }

            if (this.state.nextStep === "input_quantity") {
                const product = this.state.currentProduct || {};
                const productCodes = [product.barcode, product.default_code, product.name]
                    .map((value) => (value || "").trim())
                    .filter(Boolean);
                const canCountByProductScan =
                    this.state.quantityInputMode === "scan" &&
                    product.tracking === "none" &&
                    productCodes.includes(barcode.trim());

                if (this.state.quantityInputMode === "scan" && product.tracking === "none") {
                    if (!canCountByProductScan) {
                        this.showMessage(
                            _t("Scan the current product barcode to add one to the quantity."),
                            "danger"
                        );
                        this._flashScreen([200, 100, 100], true);
                        return;
                    }

                    const currentQuantity = Number.parseFloat(this.state.quantityInput || "0");
                    if (!Number.isFinite(currentQuantity) || currentQuantity < 0) {
                        this.showMessage(_t("Please enter a valid quantity before counting scans."), "danger");
                        return;
                    }
                    this.state.quantityInput = String(currentQuantity + 1);
                    this.showMessage(_t("Product barcode counted. Quantity increased by 1."), "success");
                    return;
                }

                this.showMessage(
                    _t("Please use the quantity input to confirm the scanned quantity."),
                    "danger"
                );
                return;
            }

            const {
                pickingId,
                locationId,
                packageId,
                productId,
                lotId,
                pendingOperation,
            } = this.scanContext;

            // Clear the displayed completion marks for the step being scanned.
            // If this barcode is an operation command (not the expected item),
            // the previous marks are restored after the backend response.
            progressBeforeScan = this._prepareStepProgressForScan(this.state.nextStep);

            const result = await this.orm.call(
                "stock.barcode.lite.scan.service",
                "process_outgoing_scan_barcode",
                [barcode, pickingId, locationId, packageId, productId, lotId, pendingOperation || false, false]
            );
            if (this._isDestroyed) return;

            if (result?.type === "operation") {
                this.state.stepProgress = progressBeforeScan;
            }

            // 先校验当前 picking 的扫描模式，不匹配就直接提示并重置
            const nextStep = result.next_step || "scan_picking";
            const scanMode = result.scan_state?.picking?.outbound_scan_mode;
            if (nextStep !== "scan_picking" && scanMode && scanMode !== "partial_pallet") {
                this.showMessage(
                    _t("This picking requires scan mode: ") + scanMode + _t(", but this page only supports partial_pallet mode. Please use the correct scanning page."),
                    "danger"
                );
                this._flashScreen([200, 100, 100], true);

                // 保留错误提示，仅清空扫描数据
                this.state.order = null;
                this.state.skipLocationStep = false;
                this.state.pallets = [];
                this.state.currentLocation = {};
                this.state.currentPallet = {};
                this.state.currentProduct = {};
                this.state.currentLot = {};
                this._resetScanContext();
                this.state.nextStep = "scan_picking";
                this.state.summary = this._getEmptySummary();
                this.state.lastScan = {};
                this.state.currentScannedPalletId = null;
                this.state.expandedPalletIds = [];
                this.state.quantityInput = "";
                this._focusBarcodeInput();
                return;
            }

            if (result.success !== false && nextStep === "confirm_whole_pallet") {
                this._applyScanResult(result, false);
                this._showAutoWholePalletConfirmation(result);
            } else {
                this._applyScanResult(result, true);
            }
        } catch (error) {
            if (progressBeforeScan) {
                this.state.stepProgress = progressBeforeScan;
            }
            console.error("[DisassemblyOutbound] scan error:", error);
            this.showMessage(this.formatError(error), "danger");
            this._flashScreen([200, 100, 100], true);
       } finally {
           this._isProcessing = false;
           if (!this._isDestroyed) {
                this.state.loading = false;
                this._reconcileFocus();
            }
       }
   }

    _showAutoWholePalletConfirmation(result) {
        const candidate = result.auto_whole_pallet_candidate || {};
        const lines = Array.isArray(candidate.lines) ? candidate.lines : [];
        const palletName = candidate.package_name || result.barcode || "";

        this._autoWholePalletDialogOpen = true;
        this.dialogService.add(
            AutoWholePalletDialog,
            {
                palletName,
                lines,
                onConfirm: () => {
                    this._autoWholePalletDialogAction = "confirm";
                    return this._confirmAutoWholePallet(result.current || {});
                },
                onCancel: () => {
                    this._autoWholePalletDialogAction = "cancel";
                    this._continuePartialPalletScan();
                },
            },
            {
                onClose: () => {
                    if (!this._autoWholePalletDialogAction && !this._isDestroyed) {
                        this._continuePartialPalletScan();
                    }
                    this._autoWholePalletDialogAction = null;
                    this._autoWholePalletDialogOpen = false;
                    if (!this._isDestroyed) {
                        this._reconcileFocus();
                    }
                },
            }
        );
    }

    async _confirmAutoWholePallet(current) {
        if (!current.picking_id || !current.location_id || !current.package_id) {
            this._continuePartialPalletScan();
            this.showMessage(_t("Pallet context is incomplete. Continue with partial picking."), "danger");
            return;
        }

        this._isProcessing = true;
        this.state.loading = true;
        try {
            const confirmResult = await this.orm.call(
                "stock.barcode.lite.scan.service",
                "process_unspecified_pallet_auto_whole_pallet_scan",
                [current.picking_id, current.location_id, current.package_id]
            );
            if (this._isDestroyed) return;

            if (confirmResult) {
                this._applyScanResult(confirmResult, true);
            } else {
                this._continuePartialPalletScan();
                this.showMessage(_t("Unable to confirm whole-pallet outbound."), "danger");
            }
        } catch (error) {
            if (!this._isDestroyed) {
                this._continuePartialPalletScan();
                this.showMessage(this.formatError(error), "danger");
                this._flashScreen([200, 100, 100], true);
            }
        } finally {
            this._isProcessing = false;
            if (!this._isDestroyed) {
                this.state.loading = false;
            }
        }
    }

    _continuePartialPalletScan() {
        this.state.nextStep = "scan_product";
        this.showMessage(_t("Please scan a product from this pallet for partial picking."), "info");
    }

    /**
     * 应用后端返回：current 更新请求上下文，scan_state 更新页面展示
     * 后端返回结构：
     * {
     *   success, type, barcode, barcode_type, message, next_step,
     *   current: { picking_id, location_id, package_id, product_id, lot_id, pending_operation },
     *   action: { name, updated_move_line_ids },
     *   scan_state: {
     *     picking: { id, name, origin, reference, partner, state, picking_type_code, outbound_scan_mode },
     *     current_location, current_pallet, current_product, current_lot,
     *     summary: { total_pallets, completed_pallets, pending_pallets, total_quantity, ... },
     *     pallets: [ { package_id, package_name, package_barcode, location_id, location_name, 
     *                  is_complete, can_ship_whole, products: [...] } ],
     *     last_scan
     *   }
     * }
     */
    _applyScanResult(result, notify = true) {
        if (!result) return;

        // `current` is the authoritative request context.
        // `scan_state` is used below only to populate display data.
        const current = result.current || {};
        this.scanContext = {
            pickingId: current.picking_id || false,
            locationId: current.location_id || false,
            packageId: current.package_id || false,
            productId: current.product_id || false,
            lotId: current.lot_id || false,
            pendingOperation: current.pending_operation || false,
        };

        const scanState = result.scan_state || {};

        // 后端选择出库单时：scan_pallet 表示该单据本身允许免扫货位，
        // scan_location 表示仍需按常规流程先扫货位。
        if (result.type === "picking") {
            this.state.skipLocationStep = result.next_step === "scan_pallet";
        } else if (!current.picking_id) {
            this.state.skipLocationStep = false;
        }

        // 更新出库单信息
        this.state.order = scanState.picking ? { ...scanState.picking } : null;

        // 更新当前picking页面基础信息
        this.state.currentLocation = scanState.current_location ? { ...scanState.current_location } : {};
        this.state.currentPallet = scanState.current_pallet ? { ...scanState.current_pallet } : {};
        this.state.currentProduct = scanState.current_product ? { ...scanState.current_product } : {};
        this.state.currentLot = scanState.current_lot ? { ...scanState.current_lot } : {};

        // 更新 summary
        this.state.summary = scanState.summary ? { ...scanState.summary } : this._getEmptySummary();

        // 深度映射 pallets 数组
        if (scanState.pallets && scanState.pallets.length > 0) {
            this.state.pallets = scanState.pallets.map(pallet => {
                return {
                    ...pallet,
                    products: (pallet.products || []).map(product => ({ ...product })),
                };
            });
        } else {
            this.state.pallets = [];
        }

        // 订单级产品需求由 scan_state.demand_products 提供，与托盘明细分开保存。
        this.state.demandProducts = Array.isArray(scanState.demand_products)
            ? scanState.demand_products.map(product => ({ ...product }))
            : [];

        // 更新 lastScan
        this.state.lastScan = scanState.last_scan ? { ...scanState.last_scan } : {};

        // 后端负责返回下一扫码步骤；托盘识别出的货位通过 current.location_id
        // 延续到后续产品、批次和数量请求，不在前端猜测或合成货位。
        this.state.nextStep = result.next_step || "scan_picking";

        // 步骤条对号表示当前轮的条码已被系统接受；不代表该托盘/产品的
        // 出库数量已经全部完成。序列号可能需要多次扫描，直到离开 scan_serial 才完成。
        this._applyStepProgressFromResult(result);

        // 记录当前扫描的托盘ID（用于UI高亮标识）
        if (this.state.currentPallet?.id) {
            this.state.currentScannedPalletId = this.state.currentPallet.id;
            // 自动展开当前扫描的托盘
            if (!this.state.expandedPalletIds.includes(this.state.currentPallet.id)) {
                this.state.expandedPalletIds = [...this.state.expandedPalletIds, this.state.currentPallet.id];
            }
        }

        // 渲染完成后展开托盘卡片
        this._expandCurrentPalletAfterRender();

        // 数量输入模式需要保留当前 product/lot 上下文，避免前端误清空
        if (result.next_step === "input_quantity") {
            this.state.currentProduct = scanState.current_product
                ? { ...scanState.current_product }
                : this.state.currentProduct;
            this.state.currentLot = scanState.current_lot
                ? { ...scanState.current_lot }
                : this.state.currentLot;
            this.state.quantityInputMode = this.state.currentProduct?.tracking === "none" ? "scan" : "manual";
            this.state.quantityInput = "";

            // 后端 current_product 缺少 move_line_id，需要从 pallets 中补全
            // 优先使用当前托盘的数据，避免跨托盘错误匹配
            const currentProductId = this.scanContext.productId;
            const currentPalletId = this.scanContext.packageId;

            if (currentProductId && scanState.pallets) {
                let fullProduct = null;

                // 优先从当前托盘查找
                if (currentPalletId) {
                    const currentPalletData = scanState.pallets.find(p => p.package_id === currentPalletId);
                    if (currentPalletData) {
                        fullProduct = currentPalletData.products?.find(p => p.product_id === currentProductId);
//                        if (fullProduct) {
//                            console.log("[_applyScanResult] FOUND in current pallet:", fullProduct);
//                        }
                    }
                }

                // 如果当前托盘没有，尝试其他托盘
                if (!fullProduct) {
                    for (const pallet of scanState.pallets) {
                        if (pallet.package_id === currentPalletId) continue;
                        fullProduct = pallet.products?.find(p => p.product_id === currentProductId);
                        if (fullProduct) {
//                            console.log("[_applyScanResult] FOUND in other pallet:", fullProduct);
                            break;
                        }
                    }
                }

                if (fullProduct) {
                    // 用 pallets 中的完整数据补充 currentProduct
                    this.state.currentProduct = {
                        ...this.state.currentProduct,
                        ...fullProduct,
                    };
//                    console.log("[_applyScanResult] AFTER补充 - currentProduct:", this.state.currentProduct);
                }
            }
        }

        // 离开数量输入模式时，清理当前产品/批次
        // 但保留 move_line_id 供后续使用（后端会清空 product_id）
        if (this.state.nextStep !== "input_quantity") {
            this.state.quantityInputMode = "manual";
            // 保存当前 move_line_id，清理后需要恢复
            const preservedMoveLineId = this.state.currentProduct?.move_line_id;

            this.state.currentProduct = scanState.current_product
                ? { ...scanState.current_product }
                : {};
            this.state.currentLot = scanState.current_lot
                ? { ...scanState.current_lot }
                : {};
            this.state.quantityInput = "";

            // 后端返回的 current_product 没有 move_line_id，需要恢复
            if (!this.state.currentProduct?.move_line_id && preservedMoveLineId) {
                this.state.currentProduct.move_line_id = preservedMoveLineId;
            }
        }

        // 提示用户
        if (notify && result.message) {
            const msgType = result.success === false ? "danger" : "success";
            this.showMessage(result.message, msgType);

            if (result.success !== false) {
                this._flashScreen([100, 200, 100], false);
            }
        }
    }

    // ═══════════════════════════════════════════════════════════════
    // 数量输入处理
    // ═══════════════════════════════════════════════════════════════

    onQuantityInput(ev) {
        this.state.quantityInputMode = "manual";
        this.state.quantityInput = ev.target.value;
    }

    onQuantityFieldFocus() {
        if (this.isScanQuantityStep) {
            this.state.quantityInputMode = "manual";
        }
    }

    toggleQuantityInputMode() {
        if (!this.isScanQuantityStep || this.state.currentProduct?.tracking !== "none") {
            return;
        }
        this.state.quantityInputMode = this.state.quantityInputMode === "scan" ? "manual" : "scan";
        this._reconcileFocus();
    }

    // ═══════════════════════════════════════════════════════════════
    // 数量提交
    // ═══════════════════════════════════════════════════════════════

    async submitQuantity(ev) {
        if (ev && ev.type === "keydown" && ev.key !== "Enter") {
            return;
        }
        if (ev) {
            ev.preventDefault();
        }

        if (this.state.loading || this._isProcessing) {
            return;
        }

        if (!this.scanContext.productId) {
            this.showMessage(_t("Please scan product first"), "danger");
            return;
        }
        const qty = parseFloat(this.state.quantityInput || "0");
        if (!qty || qty <= 0) {
            this.showMessage(_t("Please input a valid positive quantity."), "danger");
            this._flashScreen([200, 100, 100], true);
            this._reconcileFocus();
            return;
        }

        this._isProcessing = true;
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "stock.barcode.lite.scan.service",
                "process_outgoing_quantity_scan",
                [
                    "",
                    qty,
                    this.scanContext.pickingId,
                    this.scanContext.locationId,
                    this.scanContext.packageId,
                    this.scanContext.productId,
                    this.scanContext.lotId,
                    false,
                ]
            );
            if (this._isDestroyed) return;

            // 后端返回错误
            if (result.success === false) {
                this.showMessage(result.message || _t("Quantity error"), "danger");
                this._flashScreen([200, 100, 100], true);
                return;
            }

            // 正常处理：后端已经清掉了 product_id/lot_id，
            // 并返回了正确的 next_step，前端直接沿用
           this._applyScanResult(result, true);
           this.state.quantityInput = "";

        } catch (error) {
            this.showMessage(this.formatError(error), "danger");
            this._flashScreen([200, 100, 100], true);
        } finally {
            this._isProcessing = false;
            if (!this._isDestroyed) {
                this.state.loading = false;
                this._reconcileFocus();
            }
        }
    }

    async deleteOutgoingScannedLine(item) {
        const pickingId = this.scanContext?.pickingId || this.state.order?.id;
        const moveLineId = item?.move_line_id;
        if (!pickingId || !moveLineId || this.state.loading || this._isProcessing) {
            return;
        }

        this._isProcessing = true;
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "stock.barcode.lite.scan.service",
                "action_delete_outgoing_scanned_line",
                [pickingId, moveLineId]
            );
            if (this._isDestroyed) return;

            if (!result || result.success === false) {
                this.showMessage(result?.message || _t("Unable to delete the scanned serial number."), "danger");
                this._flashScreen([200, 100, 100], true);
                return;
            }

            this._applyScanResult(result, true);
        } catch (error) {
            this.showMessage(this.formatError(error), "danger");
            this._flashScreen([200, 100, 100], true);
        } finally {
            this._isProcessing = false;
            if (!this._isDestroyed) {
                this.state.loading = false;
                this._reconcileFocus();
            }
        }
    }

    // ═══════════════════════════════════════════════════════════════
    // 确认出库
    // ═══════════════════════════════════════════════════════════════

    async confirmOutbound() {
        const pickingId = this.scanContext.pickingId;
        if (!pickingId) {
            this.showMessage(_t("No order loaded"), "danger");
            return;
        }

        // 托盘：是否完成 | 是否漏扫
        if (!this.isAllComplete) {
            this.showMessage(
                _t("There are still ") + this.state.summary.pending_pallets + _t(" pallet(s) not scanned"),
                "danger"
            );
            return;
        }

        // 已完成的picking不能再次确认
        if (this.state.nextStep == "completed") {
            this.showMessage(
                _t("Outgoing picking is already completed. Cannot confirm again."),
                "danger"
            );
            return;
        }

        this.state.loading = true;
        try {
            await this.prepareOutboundPalletizationFromPda(pickingId);
        } catch (error) {
            this.showMessage(this.formatError(error), "danger");
        } finally {
            if (!this._isDestroyed) {
                this.state.loading = false;
            }
        }
    }

    // ═══════════════════════════════════════════════════════════════
    // 重置 / 退出
    // ═══════════════════════════════════════════════════════════════

    _resetScanContext() {
        this.scanContext = {
            pickingId: false,
            locationId: false,
            packageId: false,
            productId: false,
            lotId: false,
            pendingOperation: false,
        };
        this.state.quantityInputMode = "manual";
        this.state.orderProductDetailsExpanded = false;
        this.state.demandProducts = [];
        this.state.stepProgress = {
            palletDone: false,
            productDone: false,
            lotDone: false,
        };
    }

    _prepareStepProgressForScan(step) {
        const previous = { ...this.state.stepProgress };
        const progress = { ...previous };

        if (step === "scan_pallet") {
            progress.palletDone = false;
            progress.productDone = false;
            progress.lotDone = false;
        } else if (step === "scan_product") {
            progress.productDone = false;
            progress.lotDone = false;
        } else if (step === "scan_lot" || step === "scan_serial") {
            progress.lotDone = false;
        }

        this.state.stepProgress = progress;
        return previous;
    }

    _applyStepProgressFromResult(result) {
        if (!result || result.success === false) return;

        const progress = { ...this.state.stepProgress };
        switch (result.type) {
            case "pallet":
                progress.palletDone = true;
                progress.productDone = false;
                progress.lotDone = false;
                break;
            case "product":
                progress.productDone = true;
                progress.lotDone = false;
                break;
            case "lot":
                progress.lotDone = true;
                break;
            case "serial":
                // A serial-tracked product can require several serial scans.
                if (this.state.nextStep !== "scan_serial") {
                    progress.lotDone = true;
                }
                break;
            case "delete":
                progress.lotDone = false;
                break;
        }
        this.state.stepProgress = progress;
    }

    resetScan() {
        this.state.order = null;
        this.state.skipLocationStep = false;
        this.state.pallets = [];
        this.state.currentLocation = {};
        this.state.currentPallet = {};
        this.state.currentProduct = {};
        this.state.currentLot = {};
        this.state.nextStep = "scan_picking";
        this.state.message = "";
        this.state.messageType = "info";
        this.state.loading = false;
        this.state.summary = this._getEmptySummary();
        this.state.lastScan = {};
        this.state.quantityInput = "";
        this._focusBarcodeInput();
        this.state.currentScannedPalletId = null;
        this.state.expandedPalletIds = [];
        this.state.expandedSerialGroupKeys = [];
        this.state.collapsedSerialGroupKeys = [];
        this._resetScanContext();
    }

    exit() {
        super.exit();
    }

    // ═══════════════════════════════════════════════════════════════
    // 辅助方法
    // ═══════════════════════════════════════════════════════════════

    /**
     * 渲染后展开当前托盘
     * Owl 渲染完成后调用，确保 collapse 面板正确展开
     */
    _expandCurrentPalletAfterRender() {
        if (!this.state.currentScannedPalletId) return;

        const currentPalletId = this.state.currentScannedPalletId;
        const targetId = `pallet_products_${currentPalletId}`;

        const tryExpand = () => {
            // 扫描目标已变化或页面已关闭时，停止旧托盘的重试
            if (
                this._isDestroyed ||
                this.state.currentScannedPalletId !== currentPalletId
            ) {
                return true;
            }

            const el = this.el?.querySelector(`#${targetId}`);
            if (!el) return false;

            const hdr = this.el?.querySelector(`[data-bs-target="#${targetId}"]`);
            if (!el.classList.contains("show")) {
                el.classList.add("show");
                hdr?.setAttribute("aria-expanded", "true");
            }
            return true;
        };

        const delays = [50, 100, 200, 350, 500];
        const retry = (index = 0) => {
            if (tryExpand() || index >= delays.length) return;
            this._safeSetTimeout(() => retry(index + 1), delays[index]);
        };
        retry();
    }

    _getEmptySummary() {
        return {
            total_pallets: 0,
            completed_pallets: 0,
            pending_pallets: 0,
            total_quantity: 0.0,
            scanned_quantity: 0.0,
            remaining_quantity: 0.0,
            related_pending_picking_names: [],
            related_pending_picking_count: 0,
            related_picking_message: "",
        };
    }

    // ═══════════════════════════════════════════════════════════════
    // 计算属性（与模板对应）
    // ═══════════════════════════════════════════════════════════════

    get hasOrder() {
        return !!this.state.order?.id;
    }

    get hasLocation() {
        return !!this.state.currentLocation?.id;
    }

    get currentLocationName() {
        return this.state.currentLocation?.name || this.state.currentLocation?.display_name || "";
    }

    get currentLocationBarcode() {
        return this.state.currentLocation?.barcode || "";
    }

    get isScanOrderStep() {
        return this.state.nextStep === "scan_picking";
    }

    get needsLocationStep() {
        return !this.state.skipLocationStep;
    }

    get isScanLocationStep() {
        return this.state.nextStep === "scan_location";
    }

    get isScanPalletStep() {
        return this.state.nextStep === "scan_pallet";
    }

    get isScanProductStep() {
        return this.state.nextStep === "scan_product";
    }

    get isScanLotStep() {
        return this.state.nextStep === "scan_lot" || this.state.nextStep === "scan_serial";
    }

    get isScanQuantityStep() {
        return this.state.nextStep === "input_quantity";
    }

    get scanModeLabel() {
        const map = {
            scan_picking: _t("Scan Order"),
            scan_location: _t("Scan Location"),
            scan_pallet: _t("Scan Pallet"),
            scan_product: _t("Scan Product"),
            scan_lot: _t("Scan Lot/SN"),
            scan_serial: _t("Scan Serial Number"),
            input_quantity: _t("Input Quantity"),
            validate: _t("All Done"),
        };
        return map[this.state.nextStep] || _t("Scan Barcode");
    }

    get stepHint() {
        const hints = {
            scan_picking: _t("Scan outbound order barcode to start"),
            scan_location: _t("Scan storage location barcode"),
            scan_pallet: _t("Scan pallet barcode - system will detect whole or disassembly"),
            scan_product: _t("Scan product barcode from the current pallet"),
            scan_lot: _t("Scan serial number or lot number"),
            scan_serial: _t("Scan serial number for the current product"),
            input_quantity: _t("Input quantity for the current product/lot"),
            validate: _t("All pallets scanned. Click Confirm Outbound to complete."),
        };
        return hints[this.state.nextStep] || "";
    }

    get progressPercent() {
        const s = this.state.summary || {};
        const total = s.total_pallets || 0;
        const done = s.completed_pallets || 0;
        if (!total) return 0;
        return Math.round((done / total) * 100);
    }

    get isAllComplete() {
        return this.state.nextStep === "validate";
    }

    /**
     * 检查指定托盘是否为当前扫描的高亮托盘
     */
    isCurrentHighlightedPallet(palletId) {
        return this.state.currentScannedPalletId === palletId;
    }

    /**
     * 检查指定托盘是否应该展开
     */
    isPalletExpanded(palletId) {
        return this.state.expandedPalletIds.includes(palletId);
    }

    /**
     * 返回托盘产品折叠容器的 class
     */
    getPalletProductsClass(palletId) {
        return this.isPalletExpanded(palletId)
            ? "o_pallet_products collapse show"
            : "o_pallet_products collapse";
    }

    get palletList() {
        const pallets = Array.isArray(this.state.pallets) ? this.state.pallets : [];
        const currentPallet = this.state.currentPallet || {};
        if (!currentPallet.id || pallets.some((pallet) => String(pallet.package_id) === String(currentPallet.id))) {
            return pallets;
        }

        // An unspecified-pallet scan has no move line yet, so the server's
        // pallet list stays empty until the first product/serial is scanned.
        return [{
            package_id: currentPallet.id,
            package_name: currentPallet.name || currentPallet.display_name || "",
            package_barcode: currentPallet.barcode || currentPallet.name || "",
            location_name: this.state.currentLocation?.display_name || this.state.currentLocation?.name || "",
            is_complete: false,
            can_ship_whole: false,
            products: [],
        }, ...pallets];
    }

    get pendingProductPreview() {
        const pendingSteps = ["scan_lot", "scan_serial", "input_quantity"];
        const currentPalletId = this.state.currentPallet?.id;
        const currentProduct = this.state.currentProduct;
        const currentProductId = currentProduct?.id;
        if (!currentPalletId || !currentProductId || !pendingSteps.includes(this.state.nextStep)) {
            return false;
        }

        const currentPallet = this.state.pallets.find(
            (pallet) => String(pallet.package_id) === String(currentPalletId)
        );
        const alreadyScanned = (currentPallet?.products || []).some(
            (line) => String(line.product_id) === String(currentProductId)
        );
        return alreadyScanned ? false : currentProduct;
    }

    get pendingProductStatus() {
        switch (this.state.nextStep) {
            case "scan_lot":
                return _t("Waiting for lot number");
            case "scan_serial":
                return _t("Waiting for serial number");
            case "input_quantity":
                return _t("Waiting for quantity");
            default:
                return _t("Pending scan");
        }
    }

    isSerialTrackedProduct(productId) {
        if (!productId) return false;
        const demandProduct = (this.state.demandProducts || []).find(
            (product) => String(product.product_id) === String(productId)
        );
        if (demandProduct) {
            return demandProduct.tracking === "serial";
        }
        return String(this.state.currentProduct?.id) === String(productId)
            && this.state.currentProduct?.tracking === "serial";
    }

    getPalletProductGroups(pallet) {
        const groups = [];
        const serialGroupsByProduct = new Map();

        for (const item of pallet?.products || []) {
            if (!this.isSerialTrackedProduct(item.product_id)) {
                groups.push({
                    key: `line-${item.move_line_id}`,
                    product_id: item.product_id,
                    product_name: item.product_name,
                    product_barcode: item.product_barcode,
                    default_code: item.default_code,
                    tracking: false,
                    uom: item.uom,
                    scanned_quantity: item.scanned_quantity || 0,
                    quantity: item.quantity || 0,
                    is_serial: false,
                    lines: [item],
                });
                continue;
            }

            const key = `serial-${item.product_id}`;
            let group = serialGroupsByProduct.get(key);
            if (!group) {
                group = {
                    key,
                    product_id: item.product_id,
                    product_name: item.product_name,
                    product_barcode: item.product_barcode,
                    default_code: item.default_code,
                    tracking: "serial",
                    uom: item.uom,
                    scanned_quantity: 0,
                    quantity: 0,
                    is_serial: true,
                    lines: [],
                };
                serialGroupsByProduct.set(key, group);
                groups.push(group);
            }
            group.lines.push(item);
            group.scanned_quantity += Number(item.scanned_quantity || 0);
            group.quantity += Number(item.quantity || 0);
        }

        return groups;
    }

    serialGroupKey(palletId, productId) {
        const pickingId = this.scanContext?.pickingId || this.state.order?.id || "";
        return `${pickingId}:${palletId}:${productId}`;
    }

    isSerialGroupExpanded(palletId, productId) {
        const key = this.serialGroupKey(palletId, productId);
        if ((this.state.collapsedSerialGroupKeys || []).includes(key)) {
            return false;
        }
        if ((this.state.expandedSerialGroupKeys || []).includes(key)) {
            return true;
        }
        return String(this.state.currentPallet?.id) === String(palletId)
            && String(this.state.currentProduct?.id) === String(productId);
    }

    toggleSerialGroup(palletId, productId) {
        const key = this.serialGroupKey(palletId, productId);
        if (this.isSerialGroupExpanded(palletId, productId)) {
            this.state.expandedSerialGroupKeys = (this.state.expandedSerialGroupKeys || []).filter((value) => value !== key);
            this.state.collapsedSerialGroupKeys = [...new Set([...(this.state.collapsedSerialGroupKeys || []), key])];
        } else {
            this.state.collapsedSerialGroupKeys = (this.state.collapsedSerialGroupKeys || []).filter((value) => value !== key);
            this.state.expandedSerialGroupKeys = [...new Set([...(this.state.expandedSerialGroupKeys || []), key])];
        }
    }

    get orderProductLines() {
        const products = Array.isArray(this.state.demandProducts) ? this.state.demandProducts : [];
        return products.map((product, index) => ({
            ...product,
            order_product_key: `${product.product_id || product.product_barcode || "product"}-${index}`,
        }));
    }

    toggleOrderProductDetails() {
        this.state.orderProductDetailsExpanded = !this.state.orderProductDetailsExpanded;
    }

    get orderReference() {
        return this.state.order?.reference || this.state.order?.name || "";
    }

    get orderOrigin() {
        return this.state.order?.origin || "";
    }

    get orderPartner() {
        return this.state.order?.partner || "";
    }

    get outboundScanMode() {
        return this.state.order?.outbound_scan_mode || "";
    }

    get relatedPickingMessage() {
        return this.state.summary?.related_picking_message || "";
    }

    get relatedPendingPickingCount() {
        return this.state.summary?.related_pending_picking_count || 0;
    }

    get pickingDisplayName() {
        return this.state.order?.name || this.state.order?.display_name || this.state.order?.reference || "";
    }

    get pickingStateLabel() {
        const stateMap = {
            draft: "Draft",
            waiting: "Waiting",
            confirmed: "Confirmed",
            assigned: "Ready",
            done: "Done",
            cancel: "Cancelled",
        };
        const state = this.state.order?.state || "";
        return stateMap[state] || state;
    }

    get pickingStateBadgeClass() {
        const state = this.state.order?.state || "";
        const classMap = {
            draft: "secondary",
            waiting: "warning text-dark",
            confirmed: "info",
            assigned: "primary",
            done: "success",
            cancel: "danger",
        };
        return classMap[state] || "secondary";
    }
}
