  // 印記 Yinji：把各來源文件的圖層設定帶到新檔，原本隱藏的圖層仍是隱藏。
  async #yjCollectLayers(allDocumentData) {
    let config = null;
    const groups = [];
    const order = [];
    const off = [];
    for (const documentData of allDocumentData) {
      const {
        document: { xref },
      } = documentData;
      const fetch = async (dict, key) => xref.fetchIfRefAsync(dict?.getRaw(key));
      const list = async (dict, key) => {
        const value = await fetch(dict, key);
        return Array.isArray(value) ? value : [];
      };
      const catalog = await xref.fetchIfRefAsync(xref.trailer.getRaw("Root"));
      const properties = await fetch(catalog, "OCProperties");
      if (!(properties instanceof Dict)) {
        continue;
      }
      const source = await fetch(properties, "D");
      let all = await list(properties, "OCGs");
      let hidden = await list(source, "OFF");
      if (source?.get("BaseState")?.name === "OFF") {
        const on = await list(source, "ON");
        hidden = all.filter(ref => !on.some(other => other === ref));
      }
      let shown = await list(source, "Order");
      // 有頁面沒帶走時，只留留下的頁面用到的圖層（名稱也可能是個資）。
      const partial = !!documentData.yjForbidden;
      const used = ref => !partial || documentData.oldRefMapping.has(ref);
      const filterOrder = async (items, depth = 0) => {
        const result = [];
        for (const item of items) {
          const value = await xref.fetchIfRefAsync(item);
          if (Array.isArray(value)) {
            const nested = depth < 8 ? await filterOrder(value, depth + 1) : [];
            if (nested.length) {
              result.push(nested);
            }
          } else if (typeof value === "string" || used(item)) {
            result.push(item);
          }
        }
        // 只剩標題文字的群組整個拿掉。
        return result.some(item => typeof item !== "string") ? result : [];
      };
      if (partial) {
        all = all.filter(used);
        hidden = hidden.filter(used);
        shown = await filterOrder(shown);
      }
      this.currentDocument = documentData;
      const copy = value => this.#collectDependencies(value, true, xref);
      groups.push(...(await copy(all.slice())));
      off.push(...(await copy(hidden.slice())));
      order.push(...(await copy(shown.slice())));
      if (!config) {
        config = new Dict();
        for (const key of ["Name", "Creator", "Intent", "AS", "Locked", "RBGroups", "ListMode"]) {
          let value = source?.getRaw(key);
          if (partial && key === "Locked") {
            value = (await list(source, key)).filter(used);
          } else if (partial && key === "RBGroups") {
            const radio = [];
            for (const item of await list(source, key)) {
              const members = (await xref.fetchIfRefAsync(item)).filter(used);
              if (members.length) {
                radio.push(members);
              }
            }
            value = radio;
          } else if (partial && key === "AS") {
            const states = [];
            for (const item of await list(source, key)) {
              const state = (await xref.fetchIfRefAsync(item)).clone();
              const members = (await list(state, "OCGs")).filter(used);
              if (members.length) {
                state.set("OCGs", members);
                states.push(state);
              }
            }
            value = states;
          }
          if (value !== undefined) {
            config.set(key, await copy(value));
          }
        }
      }
      this.currentDocument = null;
    }
    if (!groups.length) {
      return;
    }
    config.set("Order", order);
    config.set("OFF", off);
    const properties = new Dict();
    properties.set("OCGs", groups);
    properties.set("D", config);
    this.rootDict.set("OCProperties", properties);
  }
