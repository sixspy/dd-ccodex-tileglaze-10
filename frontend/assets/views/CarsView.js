const CarsView = {
  props: ["api"],
  data() {
    return { items: [], err: "", busy: "", runNo: "TG-2026-1204-01" };
  },
  methods: {
    async load() {
      try {
        const r = await this.api("/api/mes/cars");
        this.items = r.items || [];
      } catch (e) { this.err = String(e.message || e); }
    },
    async act(path, label) {
      this.busy = label;
      this.err = "";
      try {
        await this.api("/api/mes/mis_glaze/" + path, {
          method: "POST",
          body: JSON.stringify({ run_no: this.runNo }),
        });
        await this.load();
      } catch (e) {
        this.err = label + "：" + String(e.message || e);
      } finally { this.busy = ""; }
    },
    burnLabel(c) {
      if (c.state === "returned") return "整车退回";
      if (c.state === "held") return "影子扣留";
      if (c.state === "in_kiln_blocked") return c.burnable ? "在窑可烧" : "错釉在窑·禁烧";
      return "空车";
    },
    rowClass(c) {
      if (c.false_green) return "row-false-green";
      if (c.state === "in_kiln_blocked" || c.state === "held" || c.state === "returned") return "row-mis-glaze";
      return "";
    },
  },
  async mounted() { await this.load(); },
  template: `
  <section>
    <div class="mes-filter-bar">
      <label>错釉批次<input v-model="runNo" /></label>
      <button :disabled="!!busy" @click="act('return', '整车退回')">整车退回（甲）</button>
      <button :disabled="!!busy" @click="act('hold', '影子扣留')">影子扣留（乙）</button>
      <span class="meta" v-if="busy">{{ busy }}…</span>
    </div>
    <div class="mes-table-wrap">
      <table class="mes-data">
        <thead><tr><th>窑车号</th><th>已清扫</th><th>窑压正常</th><th>装车态</th><th>车上实际釉</th><th>在窑</th><th>可烧</th><th>处置</th><th>备注</th></tr></thead>
        <tbody>
          <tr v-for="c in items" :key="c.car_no" :class="rowClass(c)">
            <td>{{ c.car_no }}</td>
            <td>{{ c.cleaned ? "是" : "否" }}</td>
            <td>{{ c.pressure_ok ? "是" : "否" }}</td>
            <td>{{ c.load_status }}</td>
            <td>{{ c.glaze_code_actual || "—" }}</td>
            <td>{{ c.in_kiln ? "是" : "否" }}</td>
            <td>{{ c.burnable ? "是" : "否" }}</td>
            <td>{{ burnLabel(c) }}</td>
            <td>{{ c.sweep_note }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="err" v-if="err">{{ err }}</p>
  </section>
  `,
};
