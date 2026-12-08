/** @odoo-module */

import { onMounted, onWillUnmount } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { useSetupAction } from "@web/search/action_hook";
import { KanbanController } from "@web/views/kanban/kanban_controller";
import { getWaybillReturnScope } from "./workbench_return_state";

const RETURN_STATE = "wdIffmWaybillReturn";
const STORAGE_PREFIX = "wd_iffm.waybill_kanban.return.";
const MAX_STORED_AGE = 12 * 60 * 60 * 1000;

/** Restore the card in view when returning from its full-page detail action. */
export class WaybillKanbanReturnController extends KanbanController {
    setup() {
        super.setup();
        this.clickedCardState = null;
        this.isMounted = false;
        this.onCardClickCapture = this.onCardClickCapture.bind(this);

        // The standard controller already saves the model and outer scroll position.
        // Add only the independently scrolling waybill column and clicked record.
        useSetupAction({
            getLocalState: () =>
                this.clickedCardState ? { [RETURN_STATE]: this.clickedCardState } : {},
        });

        onMounted(() => {
            this.isMounted = true;
            this.rootRef.el.addEventListener("click", this.onCardClickCapture, true);
            this.restoreClickedCard().catch((error) => {
                console.warn("Could not restore the waybill card position", error);
            });
        });
        onWillUnmount(() => {
            this.isMounted = false;
            this.rootRef.el.removeEventListener("click", this.onCardClickCapture, true);
        });
    }

    getStorageKey() {
        const scope = getWaybillReturnScope(this.env.config);
        return scope ? `${STORAGE_PREFIX}${scope}` : null;
    }

    onCardClickCapture(event) {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;
        }
        const target = event.target;
        const action = target.closest?.(
            'a[name="action_open_workbench_board_card"], button[name="action_open_form"]'
        );
        const cardElement = target.closest?.(".o_kanban_record");
        if (!cardElement || (!action && target !== cardElement)) {
            return;
        }

        const groupElement = cardElement.closest(".o_kanban_group");
        const group = this.model.root.groups?.find(
            (item) => String(item.id) === groupElement?.dataset.id
        );
        const records = group?.list.records || this.model.root.records || [];
        const index = records.findIndex((item) => String(item.id) === cardElement.dataset.id);
        const record = records[index];
        if (!record?.resId) {
            return;
        }

        this.clickedCardState = {
            actionId: this.env.config?.actionId || null,
            scope: getWaybillReturnScope(this.env.config),
            recordId: record.resId,
            groupField: this.model.root.groupByField?.name || null,
            groupValue: group?.value ?? null,
            loadedCount: records.length,
            pageOffset: group ? null : this.model.root.offset,
            pageLimit: group ? null : this.model.root.limit,
            groupScrollTop: groupElement?.scrollTop || 0,
            rendererScrollLeft: this.rootRef.el.querySelector(".o_kanban_renderer")?.scrollLeft || 0,
            savedAt: Date.now(),
        };
        const key = this.getStorageKey();
        if (key) {
            browser.sessionStorage.setItem(key, JSON.stringify(this.clickedCardState));
        }
    }

    takeReturnState() {
        const key = this.getStorageKey();
        let stored = null;
        if (key) {
            try {
                stored = JSON.parse(browser.sessionStorage.getItem(key));
            } catch {
                // Ignore a malformed entry from a previous browser session.
            }
            browser.sessionStorage.removeItem(key);
        }
        const actionState = this.props.state?.[RETURN_STATE];
        const state = actionState || stored;
        if (
            !state ||
            !state.recordId ||
            String(state.scope ?? state.actionId) !==
                String(getWaybillReturnScope(this.env.config)) ||
            (!actionState &&
                (!Number.isFinite(state.savedAt) || Date.now() - state.savedAt > MAX_STORED_AGE))
        ) {
            return null;
        }
        return state;
    }

    findLoadedRecord(recordId) {
        const root = this.model.root;
        if (root.isGrouped) {
            for (const group of root.groups || []) {
                const record = group.list.records.find((item) => item.resId === recordId);
                if (record) {
                    return { group, record };
                }
            }
        } else {
            const record = root.records.find((item) => item.resId === recordId);
            if (record) {
                return { group: null, record };
            }
        }
        return null;
    }

    findOriginalGroup(state) {
        if (this.model.root.groupByField?.name !== state.groupField) {
            return null;
        }
        return this.model.root.groups?.find(
            (group) => JSON.stringify(group.value ?? null) === JSON.stringify(state.groupValue)
        );
    }

    async restoreClickedCard() {
        const state = this.takeReturnState();
        if (!state) {
            return;
        }
        await new Promise((resolve) => browser.requestAnimationFrame(resolve));
        if (!this.isMounted) {
            return;
        }
        let found = this.findLoadedRecord(state.recordId);
        const originalGroup = this.findOriginalGroup(state);
        if (!found && originalGroup) {
            if (originalGroup.isFolded) {
                await originalGroup.toggle();
            }
            if (originalGroup.list.records.length < state.loadedCount) {
                await originalGroup.list.load({ limit: state.loadedCount });
            }
            found = this.findLoadedRecord(state.recordId);
        } else if (!found && !this.model.root.isGrouped && Number.isInteger(state.pageOffset)) {
            await this.model.root.load({ offset: state.pageOffset, limit: state.pageLimit });
            found = this.findLoadedRecord(state.recordId);
        }
        await new Promise((resolve) => browser.requestAnimationFrame(resolve));
        if (!this.isMounted || !found) {
            return;
        }

        const cards = this.rootRef.el.querySelectorAll(".o_kanban_record");
        const card = [...cards].find((element) => element.dataset.id === String(found.record.id));
        if (!card) {
            return;
        }
        const renderer = this.rootRef.el.querySelector(".o_kanban_renderer");
        if (renderer) {
            renderer.scrollLeft = state.rendererScrollLeft || 0;
        }
        const groupElement = card.closest(".o_kanban_group");
        if (groupElement && groupElement.scrollHeight > groupElement.clientHeight + 1) {
            groupElement.scrollIntoView({ block: "nearest", inline: "nearest" });
            if (found.group === originalGroup) {
                groupElement.scrollTop = state.groupScrollTop || 0;
            }
            const groupRect = groupElement.getBoundingClientRect();
            const cardRect = card.getBoundingClientRect();
            const headerHeight = groupElement.querySelector(".o_kanban_group_header")
                ?.getBoundingClientRect().height || 0;
            if (cardRect.top < groupRect.top + headerHeight || cardRect.bottom > groupRect.bottom) {
                groupElement.scrollTop += cardRect.top + cardRect.height / 2 -
                    groupRect.top - groupRect.height / 2;
            }
        } else {
            card.scrollIntoView({ block: "center", inline: "nearest" });
        }
    }
}
