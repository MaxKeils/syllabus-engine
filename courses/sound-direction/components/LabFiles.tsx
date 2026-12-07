import code from "../resources/localizer.py?url";
import toolkit from "../resources/diploma-kit.zip?url";
import blind from "../resources/independent-lab.zip?url";
import labels from "../resources/independent-truth.csv?url";
import locata from "../resources/locata-task1-excerpts.zip?url";

const guide = new URL("../resources/lab-guide.md", import.meta.url).href;
const diplomaGuide = new URL("../resources/diploma-guide.md", import.meta.url).href;

export function LabFiles() {
  return <div className="sound-lab-files">
    <a className="btn sm" href={code} download="localizer.py">Скачать модель на Python</a>
    <a className="btn sm soft" href={guide} download="lab-guide.md">Скачать протокол и план испытаний</a>
  </div>;
}

export function DiplomaFiles({ set = "kit" }: { set?: "kit" | "blind" | "locata" }) {
  const downloads = {
    kit: [
      [toolkit, "diploma-kit.zip", "Скачать Python-инструменты"],
      [diplomaGuide, "diploma-guide.md", "Скачать методичку и рубрику"],
    ],
    blind: [
      [blind, "independent-lab.zip", "Скачать записи без эталона"],
      [labels, "independent-truth.csv", "Скачать эталон после сдачи прогнозов"],
    ],
    locata: [[locata, "locata-task1-excerpts.zip", "Скачать записи LOCATA и разметку"]],
  } as const;
  return <div className="sound-lab-files">
    {downloads[set].map(([href, name, label], index) =>
      <a key={name} className={index === 0 ? "btn sm" : "btn sm soft"} href={href} download={name}>{label}</a>
    )}
  </div>;
}
