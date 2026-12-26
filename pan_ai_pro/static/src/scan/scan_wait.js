/** @odoo-module */
// Copyright 2025-2026 Pantalytics B.V. All rights reserved.
// SPDX-License-Identifier: Elastic-2.0
import { Component, onWillDestroy, xml } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

const EVERY = 2000;

/**
 * "Scanning" on a form whose document is with the model: asks now and then
 * whether it is done and then loads the record again. A form somebody is
 * typing in is left alone until it is saved.
 */
export class ScanWait extends Component {
    static template = xml`<span><i class="fa fa-spinner fa-spin me-2" aria-hidden="true"/><t t-out="this.label"/></span>`;
    static props = standardWidgetProps;

    setup() {
        this.orm = useService("orm");
        this.label = _t("Scanning");
        this.gone = false;
        this.next();
        onWillDestroy(() => {
            this.gone = true;
            clearTimeout(this.timer);
        });
    }

    next() {
        if (!this.gone) {
            this.timer = setTimeout(() => this.look(), EVERY);
        }
    }

    async look() {
        const { record } = this.props;
        const id = record.resId;
        if (id && record.data.pan_ai_scan_state === "running") {
            try {
                const [now] = await this.orm.silent.read(record.resModel, [id], ["pan_ai_scan_state"]);
                const done = now && now.pan_ai_scan_state !== "running";
                if (done && record.resId === id && !(await record.isDirty())) {
                    await record.model.load();
                }
            } catch {
                // offline for a moment: look again
            }
        }
        this.next();
    }
}

registry.category("view_widgets").add("pan_ai_scan_wait", { component: ScanWait });
