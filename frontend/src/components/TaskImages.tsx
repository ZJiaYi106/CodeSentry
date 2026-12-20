import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, errorText } from "../lib/api";
import { imageError, readImage } from "../lib/images";
import { Busy, Dialog } from "./UI";

export function useTaskImages() {
  const [items, setItems] = useState<{ file: File; url: string }[]>([]);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const clear = () => {
    generation.current++;
    setItems([]);
    setError("");
  };
  const add = (files: File[]) => {
    const problem = imageError([...items.map(item => item.file), ...files]);
    setError(problem);
    if (problem) return;
    const current = generation.current;
    const incoming = files.map(file => ({ file, url: "" }));
    setItems(prev => [...prev, ...incoming]);
    for (const item of incoming) {
      void readImage(item.file).then(url => {
        setItems(prev => prev.map(entry => entry === item ? { ...entry, url } : entry));
      }).catch(err => {
        if (current !== generation.current) return;
        setItems(prev => prev.filter(entry => entry !== item));
        setError(errorText(err));
      });
    }
  };
  const remove = (index: number) => {
    setItems(prev => prev.filter((_, i) => i !== index));
    setError("");
  };
  return { urls: items.map(item => item.url), pending: items.some(item => !item.url),
    add, remove, clear, error, dismiss: () => setError("") };
}

export function ImageStrip({ urls, remove }: { urls: string[]; remove?: (index: number) => void }) {
  const [preview, setPreview] = useState<string>();
  if (!urls.length) return null;
  return <div className="image-strip" aria-label="任务图片">
    {urls.map((url, index) => <div key={index} className="image-tile">
      <button type="button" className="image-thumb" disabled={!url}
        aria-label={"预览图片 " + (index + 1)} onClick={() => setPreview(url)}>
        {url ? <img src={url} alt={"附图 " + (index + 1)}/> : <Busy label="正在读取图片"/>}
      </button>
      {remove && <button className="image-remove" type="button" aria-label={"移除图片 " + (index + 1)}
        onClick={() => remove(index)}><X/></button>}
    </div>)}
    {preview && urls.includes(preview) && <Dialog title="图片预览" kind="image-modal" onClose={() => setPreview(undefined)}>
      <img src={preview} alt="图片预览"/>
    </Dialog>}
  </div>;
}

export function StoredImages({ taskId }: { taskId: string }) {
  const [urls, setUrls] = useState<string[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void api<string[]>("/tasks/" + taskId + "/images", "GET", undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setUrls(value); })
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); });
    return () => controller.abort();
  }, [taskId]);
  if (error) return <small role="alert">{error}</small>;
  return urls ? <ImageStrip urls={urls}/> : <Busy label="正在载入图片"/>;
}
