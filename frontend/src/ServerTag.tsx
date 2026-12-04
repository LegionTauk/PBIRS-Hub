import { selectedServer, serverName, useServers } from "./servers";

/** Подпись сервера у отчёта, когда в хабе несколько серверов и выбраны «Все серверы». */
export function ServerTag({ id }: { id?: string }) {
  const { items, multi } = useServers();
  if (!multi || !id || selectedServer()) return null;
  return <span className="server-tag">{serverName(items, id)}</span>;
}
