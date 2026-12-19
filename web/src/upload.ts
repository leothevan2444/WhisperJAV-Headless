export type UploadItem = {
  file: File;
  key: string;
  progress: number;
  error?: string;
  id?: string;
};
export function uploads(files: File[]) {
  return files.map((file) => ({
    file,
    key: crypto.randomUUID?.() ?? Math.random().toString(36),
    progress: 0,
  }));
}
export function upload(
  item: UploadItem,
  route: string,
  payload: string | undefined,
  progress: (n: number) => void,
) {
  return new Promise<string>((ok, fail) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/" + route);
    xhr.setRequestHeader("Idempotency-Key", item.key);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) progress(Math.floor((e.loaded * 100) / e.total));
    };
    xhr.onerror = xhr.onabort = () => fail(Error("上传中断"));
    xhr.responseType = "json";
    xhr.onload = () => {
      if (xhr.status === 401) window.dispatchEvent(new Event("auth-required"));
      if (xhr.status === 202 && xhr.response?.id) ok(xhr.response.id);
      else
        fail(
          Error(
            typeof xhr.response?.detail === "string"
              ? xhr.response.detail
              : "提交失败 " + xhr.status,
          ),
        );
    };
    const form = new FormData();
    form.append("file", item.file);
    if (payload) form.append("request", payload);
    xhr.send(form);
  });
}
