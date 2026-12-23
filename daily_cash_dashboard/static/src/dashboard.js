/** @odoo-module **/

import { Component, onWillStart, useEffect, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const notes = [20000, 10000, 5000, 1000, 500, 200, 100, 50];

export class CashDashboard extends Component {
    static template = "daily_cash_dashboard.Main";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notes = notes;
        this.tabs = ["Transactions", "Cash Closing", "Summary Report"];
        this.s = useState({data: null, journal: 0, analytic: 0, period: "day", tab: 0, query: "",
            busy: false, page: 0, counts: {}, actual: "", error: ""});
        const plot = useRef("trend");
        onWillStart(() => loadBundle("web.chartjs_lib"));
        onWillStart(() => this.load());
        useEffect((canvas, trend) => {
            if (canvas && trend) {
                const chart = new Chart(canvas, this.series);
                return () => chart.destroy();
            }
        }, () => [plot.el, this.s.data?.trend]);
    }

    async load(change = {}) {
        const s = this.s;
        const args = {date: s.data?.date || false, period: s.period, journal_id: s.journal, analytic_id: s.analytic, ...change};
        s.busy = true;
        try {
            const data = await this.orm.call("daily.cash.closing", "get_daily_flow", [], args);
            Object.assign(s, {data, journal: args.journal_id, analytic: args.analytic_id, period: args.period,
                query: "", page: 0, counts: {}, error: "",
                actual: data.totals[0]?.session && !data.totals[0].actual &&
                    data.totals[0].state !== "closed" ? "" : data.totals[0]?.actual ?? ""});
            this.format = new Intl.NumberFormat("en-US", {maximumFractionDigits: data.digits});
        } catch (e) {
            s.error = e.data?.message || e.message;
        } finally {
            s.busy = false;
        }
    }

    money(value) {
        return this.format.format(value);
    }

    get summary() {
        const result = {incoming: 0, outgoing: 0, opening: 0, bank: 0, expected: 0, transfer: 0};
        for (const j of this.s.data.totals) {
            for (const key of ["opening", "incoming", "outgoing", "transfer", "expected"]) {
                result[key] += j[key];
            }
            if (j.type === "bank") {
                result.bank += j.expected;
            }
        }
        result.net = result.incoming - result.outgoing;
        if (this.s.analytic) {
            return {incoming: result.incoming, outgoing: result.outgoing, net: result.net};
        }
        const shifts = this.s.data.totals.filter(j => j.session);
        if (shifts.length) {
            result.morning = shifts.reduce((sum, j) => sum + j.morning, 0);
            result.cashierExpected = shifts.reduce((sum, j) => sum +
                (j.state === "closed" ? j.snapshot : j.count_expected), 0);
        }
        return result;
    }

    get indicators() {
        const day = this.s.period === "day";
        const items = [
            day ? ["morning", "Morning Opening Cash", "sun-o"] : ["opening", "Opening Balance", "calendar"],
            ["incoming", "Total Cash In", "arrow-down"],
            ["outgoing", "Total Cash Out", "arrow-up"],
            ["net", "Net Cash Flow", "exchange"],
            day ? ["cashierExpected", "Expected Closing Cash", "calculator"] : ["expected", "Closing Balance", "calculator"],
            ["bank", "Bank & Wallet Balance", "university"],
        ];
        return [[items[0]], items.slice(1, 3), [items[3]], items.slice(4)];
    }

    get series() {
        const trend = this.s.data.trend;
        const days = Object.keys(trend).sort();
        const compact = new Intl.NumberFormat("en-US", {notation:"compact", maximumFractionDigits:2});
        return {
            type: "bar",
            data: {
                labels: days.map(day => day.slice(5).replace("-", "/")),
                datasets: ["Cash In", "Cash Out"].map((label, i) => ({
                    label, data: days.map(day => trend[day][i]),
                    backgroundColor: i ? "#cf4855" : "#13855c",
                    maxBarThickness: 28, borderRadius: 3,
                })),
            },
            options: {
                maintainAspectRatio: false, animation: false,
                interaction: {mode: "index", intersect: false},
                scales: {
                    x: {grid: {display: false}, ticks: {maxRotation: 0, maxTicksLimit: 8}},
                    y: {beginAtZero: true, ticks: {maxTicksLimit: 6, callback: n => compact.format(n)}},
                },
                plugins: {
                    legend: {display: false},
                    tooltip: {callbacks: {
                        title: items => days[items[0].dataIndex],
                        label: item => item.dataset.label + ": " + this.money(item.parsed.y),
                        footer: items => {
                            const [a, b] = trend[days[items[0].dataIndex]];
                            return "Net: " + this.money(a - b);
                        },
                    }},
                },
            },
        };
    }

    get filtered() {
        const query = this.s.query.trim().toLowerCase();
        return this.s.data.rows.filter(r =>
            [r.ref, r.label, r.category, r.journal].some(v => v.toLowerCase().includes(query)));
    }

    get single() {
        return !this.s.analytic && this.s.period === "day" && this.s.journal ? this.s.data.totals[0] : null;
    }

    selectClosing(j) {
        if (j.state === "closed") {
            return this.openRecord("daily.cash.closing", j.closing);
        }
        if (j.cashier && !j.session) {
            return this.openMorning(j);
        }
        if (!this.single) {
            return this.load({journal_id: j.id});
        }
        document.querySelector(".o_daily_flow .lower input")?.focus();
    }

    countCash() {
        this.s.actual = this.notes.reduce((sum, note) => sum + note * Number(this.s.counts[note] || 0), 0);
    }

    openRecord(model, id) {
        return this.action.doAction({type: "ir.actions.act_window", res_model: model,
            res_id: id, views: [[false, "form"]], target: "new", context: {form_view_initial_mode: "readonly"}},
            {onClose: () => this.load()});
    }

    openMorning(j) {
        return this.action.doAction("daily_cash_closing.action_morning_cash", {
            additionalContext: {default_date: this.s.data.date, default_journal_id: j.id},
            onClose: () => this.load(),
        });
    }

    async closing(j) {
        const s = this.s;
        if (!j || s.busy) {
            return;
        }
        s.busy = true;
        try {
            let id = j.closing;
            if (j.state !== "closed" && s.actual !== "") {
                const actual = Number(s.actual);
                if (!Number.isFinite(actual)) {
                    return;
                }
                if (id) {
                    await this.orm.write("daily.cash.closing", [id], {actual_counted: actual});
                } else {
                    [id] = await this.orm.create("daily.cash.closing", [{
                        date: s.data.date, journal_id: j.id, actual_counted: actual,
                    }]);
                }
            }
            await this.action.doAction({type: "ir.actions.act_window", res_model: "daily.cash.closing",
                res_id: id || false, views: [[false, "form"]], target: "new",
                context: {default_date: s.data.date, default_journal_id: j.id}},
                {onClose: () => this.load()});
        } finally {
            s.busy = false;
        }
    }

    print() {
        window.print();
    }

    csv() {
        const rows = [["Date", "Reference", "Description", "Journal", "Category", "Type", this.s.data.currency],
            ...this.filtered.map(r => [r.date, r.ref, r.label, r.journal, r.category,
                r.incoming ? "In" : "Out", r.amount])];
        const quote = v => {
            const prefix = typeof v === "string" && /^[\s]*[=+@-]/.test(v) ? "'" : "";
            return '"' + prefix + String(v).replaceAll('"', '""') + '"';
        };
        const csv = rows.map(row => row.map(quote).join(",")).join("\r\n");
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob(["\uFEFF", csv], {type: "text/csv;charset=utf-8"}));
        link.download = "cash-flow-" + this.s.data.start + "-" + this.s.data.end + ".csv";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
}

registry.category("actions").add("daily_cash_dashboard.main", CashDashboard);
