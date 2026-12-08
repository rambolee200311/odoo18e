/** @odoo-module **/

import { browser } from "@web/core/browser/browser";
import { useSetupAction } from "@web/search/action_hook";

const WORKBENCH_STATE_KEY = "wdIffmWorkbenchState";
const WORKBENCH_STORAGE_PREFIX = "wd_iffm.workbench.return.";
const WAYBILL_STORAGE_PREFIX = "wd_iffm.waybill_kanban.return.";
const MAX_STORED_AGE = 12 * 60 * 60 * 1000;
const VIEW_TYPES = new Set(["list", "kanban", "calendar"]);
const FILTER_FIELDS = [
    "project_id",
    "shipping_company_id",
    "eta_date_from",
    "eta_date_to",
];
const VIEW_ACTION_CALLBACKS = [
    "__beforeLeave__",
    "__getGlobalState__",
];

function copyFilters(filters = {}) {
    return Object.fromEntries(FILTER_FIELDS.map((field) => [field, filters?.[field] ?? ""]));
}

function sameFilters(left, right) {
    return FILTER_FIELDS.every((field) => left[field] === right[field]);
}

function readStoredJson(key) {
    try {
        return JSON.parse(browser.sessionStorage.getItem(key));
    } catch {
        return null;
    }
}

export function getWaybillReturnScope(config) {
    // A client action recreated from the URL can have no numeric action ID.
    return config?.actionType === "ir.actions.client"
        ? "wd_iffm_workbench"
        : config?.actionId || null;
}

function getStorageKeys(workbench) {
    const scope = getWaybillReturnScope(workbench.env.config);
    return scope
        ? {
              workbench: `${WORKBENCH_STORAGE_PREFIX}${scope}`,
              waybill: `${WAYBILL_STORAGE_PREFIX}${scope}`,
          }
        : null;
}

function takeStoredReturn(workbench) {
    const keys = getStorageKeys(workbench);
    if (!keys) {
        return null;
    }
    const stored = readStoredJson(keys.workbench);
    browser.sessionStorage.removeItem(keys.workbench);
    const waybill = readStoredJson(keys.waybill);
    if (
        !stored ||
        !waybill ||
        stored.recordId !== waybill.recordId ||
        stored.cardSavedAt !== waybill.savedAt ||
        !Number.isFinite(stored.savedAt) ||
        Date.now() - stored.savedAt > MAX_STORED_AGE
    ) {
        return null;
    }
    return stored;
}

function saveReturnForWaybill(workbench, state) {
    const keys = getStorageKeys(workbench);
    if (!keys) {
        return;
    }
    const waybill = readStoredJson(keys.waybill);
    if (!waybill?.recordId) {
        return;
    }

    // The child search model stores Group By in global state. Capture only that
    // serializable value for a browser Back that recreates the client action.
    let searchModel = null;
    for (const callback of workbench.env.__getGlobalState__?.callbacks || []) {
        try {
            const value = callback()?.searchModel;
            if (typeof value === "string") {
                searchModel = value;
                break;
            }
        } catch {
            // A detached child must not prevent the detail action from opening.
        }
    }
    try {
        browser.sessionStorage.setItem(
            keys.workbench,
            JSON.stringify({
                state,
                searchModel,
                recordId: waybill.recordId,
                cardSavedAt: waybill.savedAt,
                savedAt: Date.now(),
            })
        );
    } catch {
        // Odoo's action-local state still handles an ordinary breadcrumb return.
    }
}

/** Keep the workbench selection and its embedded View together in Odoo's action state. */
export function useWorkbenchReturnState(workbench) {
    const storedReturn = takeStoredReturn(workbench);
    const saved = workbench.props.state?.[WORKBENCH_STATE_KEY] || storedReturn?.state;
    const canRestore =
        saved &&
        workbench.cardConfigs[saved.activeTab] &&
        VIEW_TYPES.has(saved.activeView);
    if (canRestore) {
        workbench.state.activeTab = saved.activeTab;
        workbench.state.activeView = saved.activeView;
        workbench.state.filters = copyFilters(saved.filters);
    }

    useSetupAction({
        getLocalState: () => {
            const state = {
                activeTab: workbench.state.activeTab,
                activeView: workbench.state.activeView,
                filters: copyFilters(workbench.state.filters),
            };
            saveReturnForWaybill(workbench, state);
            return { [WORKBENCH_STATE_KEY]: state };
        },
    });

    let pendingViewRestore = canRestore
        ? {
              activeTab: saved.activeTab,
              activeView: saved.activeView,
              filters: copyFilters(saved.filters),
          }
        : null;

    return {
        getEmbeddedViewProps(activeTab, activeView) {
            // Keep the search state (including Group By) and pending-write checks.
            // Do not forward the child's local-state recorder: its root may be gone
            // when Odoo saves the workbench action during navigation.
            const props = {};
            for (const name of VIEW_ACTION_CALLBACKS) {
                if (workbench.env[name]) {
                    props[name] = workbench.env[name];
                }
            }

            if (pendingViewRestore) {
                const matches =
                    pendingViewRestore.activeTab === activeTab &&
                    pendingViewRestore.activeView === activeView &&
                    sameFilters(pendingViewRestore.filters, workbench.state.filters);
                if (matches) {
                    const globalState = { ...workbench.props.globalState };
                    if (!globalState.searchModel && storedReturn?.searchModel) {
                        globalState.searchModel = storedReturn.searchModel;
                    }
                    if (Object.keys(globalState).length) {
                        props.globalState = globalState;
                    }
                }
                // The waybill controller restores its card from session storage.
                pendingViewRestore = null;
            }
            return props;
        },
    };
}
