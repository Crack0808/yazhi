(() => {
  const editor = document.querySelector("#compose");
  if (editor) {
    const content = editor.elements.content;
    const count = editor.querySelector("output");
    const title = editor.elements.headline;
    const account = editor.elements.account_id;
    const tag = editor.elements.public_tag;
    const tagField = editor.querySelector('[data-tag-field]');
    const tagTitle = document.querySelector('[data-tag-title]');
    const tagValue = document.querySelector('[data-tag-value]');
    const initialTag = tag?.querySelector('option[selected]')?.value || '';
    const tagMode = () => account?.selectedOptions[0]?.dataset.tagMode || '';
    const showTag = () => {
      if (!tag) return;
      const mode = tagMode();
      tagField.hidden = tagField.disabled = !mode;
      tagTitle.hidden = tagValue.hidden = !mode || !tag.value;
      const shown = (mode === 'instagram' ? '#' : '') + tag.value;
      tagValue.textContent = mode && tag.value ? shown : '';
      const note = tagField.querySelector('#tag-note');
      if (!mode || !tag.value) note.textContent = '工作台不會額外加上標籤。追蹤設定維持不變。';
      else if (mode === 'instagram') note.textContent =
        '發布時會在圖片說明末尾加入 ' + shown + '，已有相同標籤時不重複加入。';
      else note.textContent =
        '發布時會將「' + shown + '」填入方格子文章關鍵字欄，無法確認時停止送出。';
    };
    const image = editor.elements.media_url;
    const video = editor.elements.video;
    const photo = editor.elements.image;
    const media = editor.querySelectorAll("[data-media]");
    const selectedAPI = () => account?.selectedOptions[0]?.dataset.api || "";
    const initial = account?.querySelector("option[selected]")?.value || "";
    const changed = () => content.value !== content.defaultValue || title.value !== title.defaultValue ||
      (tag && tag.value !== initialTag) ||
      (image && selectedAPI() === "instagram" && image.value !== image.defaultValue) ||
      (account && initial !== account.value);
    const setup = document.querySelectorAll('.publish-grid a[data-setup]');
    setup.forEach(link => link.dataset.original = link.lastChild.textContent);
    const refresh = () => {
      showTag();
      count.textContent = Array.from(content.value).length + " 字";
      setup.forEach(link => {
        link.lastChild.textContent = (changed() ? "儲存草稿並" : "") + link.dataset.original;
      });
    };
    setup.forEach(link => link.addEventListener("click", event => {
      if (changed() && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        editor.requestSubmit(editor.querySelector('button[value="' + link.dataset.setup + '"]'));
      }
    }));
    refresh();
    content.addEventListener("input", refresh);
    title.addEventListener("input", refresh);
    image?.addEventListener("input", refresh);
    tag?.addEventListener("change", refresh);
    photo?.addEventListener("change", () => {
      const file = photo.files[0];
      const error = file && (!/\.jpe?g$/i.test(file.name) || !file.size || file.size > 8 * 1024 ** 2)
        ? "請選擇 8 MiB 以內的 JPEG 圖片。" : "";
      photo.setCustomValidity(error);
      if (error) photo.reportValidity();
    });
    video?.addEventListener("change", () => {
      const file = video.files[0];
      let error = "";
      if (file && !/\.(mp4|mov|webm)$/i.test(file.name)) error = "請選擇 MP4、MOV 或 WebM 影片。";
      else if (file && (!file.size || file.size > 1024 ** 3)) error = "影片不可為空，且不得超過 1 GiB。";
      video.setCustomValidity(error);
      if (error) video.reportValidity();
    });
    if (account) {
      const submit = editor.querySelector('button[data-blocked]');
      const update = () => {
        const selected = account.selectedOptions[0];
        const api = selectedAPI();
        media.forEach(group => {
          group.hidden = group.disabled = group.dataset.media !== api;
        });
        if (["photo", "youtube"].includes(api)) submit.formEnctype = "multipart/form-data";
        else submit.removeAttribute("formenctype");
        submit.disabled = submit.dataset.blocked === "1" || !account.value;
        submit.querySelector("[data-caption]").textContent = selected?.dataset.caption || "選擇帳號";
        document.querySelector("[data-publish-hint]").textContent =
          selected?.dataset.hint || "選擇帳號後將顯示對應的發布方式。";
        editor.querySelector("[data-need-account]").hidden = !!account.value;
        for (const field of ["label", "platform", "host"]) {
          const cell = document.querySelector(".pub-info dd[data-" + field + "]");
          cell.textContent = selected?.dataset[field] || cell.dataset.fallback || "待選擇";
        }
        refresh();
      };
      account.addEventListener("change", () => {
        if (tag) tag.value = "";
        // 防止把上一個帳號選的本機素材送到另一個帳號。
        for (const input of [photo, video]) {
          if (!input) continue;
          input.value = "";
          input.setCustomValidity("");
        }
        update();
      });
      update();
    }
    let sending = false;
    editor.addEventListener("submit", event => {
      if (sending) { event.preventDefault(); return; }
      const publishing = event.submitter?.value === "publish";
      const upload = publishing && ["photo", "youtube"].includes(selectedAPI());
      editor.enctype = upload ? "multipart/form-data" : "application/x-www-form-urlencoded";
      if (video) video.disabled = !upload || selectedAPI() !== "youtube";
      if (photo) photo.disabled = !upload || selectedAPI() !== "photo";
      if (publishing) {
        sending = true;
        editor.setAttribute("aria-busy", "true");
        count.textContent = upload ? "正在傳送素材，請勿關閉此頁…" : "正在發布…";
      }
    });
    window.addEventListener("pageshow", event => {
      if (event.persisted && sending) location.reload();
      else {
        showTag();
        if (video) video.disabled = false;
        if (photo) photo.disabled = false;
      }
    });
  }
  const receipt = document.querySelector("[data-watch]");
  if (receipt) {
    const url = new URL(location.href);
    url.searchParams.set("version_only", "1");
    async function poll() {
      try {
        if (!document.hidden) {
          const response = await fetch(url, {cache:"no-store"});
          if (response.ok) {
            const version = (await response.text()).trim();
            if (/^\d+$/.test(version) && version !== receipt.dataset.watch) {
              location.replace(location.href);
              return;
            }
          }
        }
      } catch { /* 工作台重新啟動後再查詢，不會重新送出文章。 */ }
      setTimeout(poll, 4000);
    }
    setTimeout(poll, 1500);
  }
})();
