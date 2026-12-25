import { mount, signal, Text } from "nsh";
import { Button } from "nsh/base";
import { pickScreenshot } from "../screenshots";

// 只显示合成字节是否按预期读回，不显示文件信息或内容。
function PickerProbe() {
  const result = signal("选择");
  async function pick() {
    try { result.set(await pickScreenshot() === "/9j/" ? "通过" : "不符"); }
    catch { result.set("拒绝"); }
  }
  return <Button testID="pick" onPress={pick}><Text>{result()}</Text></Button>;
}
mount(PickerProbe);
