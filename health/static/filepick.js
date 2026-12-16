// Выбор файлов: своя кнопка вместо системной «Choose Files», перетаскивание, список выбранного.
document.querySelectorAll("label.filepick").forEach((box) => {
  const input = box.querySelector("input[type=file]");
  const out = box.querySelector("[data-files]");
  const empty = out.textContent;
  const show = () => {
    const names = [...input.files].map((f) => f.name);
    out.textContent = names.length ? names.join(", ") : empty;
    box.classList.toggle("has", names.length > 0);
  };
  input.addEventListener("change", show);
  ["dragenter", "dragover"].forEach((e) => box.addEventListener(e, (ev) => { ev.preventDefault(); box.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((e) => box.addEventListener(e, () => box.classList.remove("drag")));
  box.addEventListener("drop", (ev) => {
    ev.preventDefault();
    input.files = ev.dataTransfer.files;
    show();
  });
});
