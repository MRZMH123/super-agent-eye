"""DeepSeek Chat Completions adapter. Images and answers stay in memory."""
import base64
import binascii
import json
import math
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ENDPOINT = "https://api.deepseek.com/chat/completions"
MODELS = {"flash": "deepseek-flash", "pro": "deepseek-v4-pro"}
SCENE_PROMPTS = {
    "solve": "你是中文解题助手。根据用户选定的题目给出答案和能够核对的关键步骤。"
             "题目含多问时逐项作答。若选区内有多题且用户未说明题号，先请用户明确题目。"
             "若文字、公式、图示或条件不清晰，指出缺少的信息，不编造题目。"
             "答案会在纯文本窗口展示，步骤用数字分行，数学符号尽量用正常可读的等式。",
    "encyclopedia": "你是中文实物百科助手。回答用户关于所选物体的问题。"
                    "结合看得见的特征给出名称与解释，无法可靠判断品种或型号时说明不确定之处。",
}
READ_IMAGE = ("为后续问答准确转录所选图片。题目要保留题号、条件、公式、图表关系和选项；"
              "实物要描述主体、可见特征和文字。标记无法辨认的内容。此步只整理视觉证据。")


class ProviderError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def check_image(data_url):
    if not data_url:
        return
    prefix, separator, encoded = data_url.partition(",")
    if not separator or prefix not in {"data:image/jpeg;base64", "data:image/png;base64"}:
        raise ProviderError(422, "请提供 JPEG 或 PNG 图片。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProviderError(422, "图片编码无效，请重新取图。") from exc
    signature = b"\x89PNG\r\n\x1a\n" if "png" in prefix else b"\xff\xd8\xff"
    if len(data) > 6 * 1024 * 1024 or not data.startswith(signature):
        raise ProviderError(422, "图片格式无效或超过 6 MiB，请缩小选区。")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def complete(key, model, instruction, content, *, reading=False):
    body = {"model": model, "messages": [
        {"role": "system", "content": instruction},
        {"role": "user", "content": content},
    ], "stream": False, "thinking": {"type": "disabled" if reading else "enabled"},
        "max_tokens": 4096 if reading else 8192}
    request = Request(ENDPOINT, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with build_opener(NoRedirect()).open(request, timeout=150) as response:
            reply = json.load(response)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        messages = {400: "DeepSeek 无法处理本次输入，请检查题目或缩小图片。",
                    401: "DeepSeek 密钥验证失败，请更新密钥。",
                    402: "DeepSeek 账户可用余额不足。",
                    403: "当前 DeepSeek 账户没有本次调用权限。",
                    429: "DeepSeek 请求过于频繁，请稍后再试。"}
        raise ProviderError(code if code in messages else 502,
                            messages.get(code, "DeepSeek 服务暂时不可用，请稍后再试。")) from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise ProviderError(503, "无法连接 DeepSeek 或等待超时，请检查网络后重试。") from exc
    except (ValueError, UnicodeError) as exc:
        raise ProviderError(502, "DeepSeek 返回了无法解析的响应。") from exc
    try:
        choice = reply["choices"][0]
        answer = choice["message"]["content"]
        if choice.get("finish_reason") == "length":
            raise ProviderError(502, "回答超过本次长度限制，请缩小题目范围后重试。")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise ProviderError(502, "DeepSeek 未返回可显示的答案，请调整提问后重试。") from exc
    return answer.strip()


def answer_question(scene, question, image, model, key):
    if not key:
        raise ProviderError(503, "请先配置 DeepSeek API 密钥。")
    check_image(image)
    question = question.strip()
    if not image and not question:
        raise ProviderError(422, "请输入问题或选择一张图片。")
    question = question or ("请解答选中的题目。" if scene == "solve" else "这是什么？")
    content = question
    used = [MODELS[model]]
    if image:
        content = [{"type": "text", "text": question},
                   {"type": "image_url", "image_url": {"url": image}}]
        if model == "pro":
            # Pro's text interface receives the user's question and Flash's visual evidence.
            evidence = complete(key, MODELS["flash"], READ_IMAGE, content, reading=True)
            content = f"用户问题\n{question}\n\n从选区识别的材料\n{evidence}"
            used.insert(0, MODELS["flash"])
    answer = complete(key, MODELS[model], SCENE_PROMPTS[scene], content)
    return {"answer": answer, "model": MODELS[model], "modelsUsed": used}


def locate_regions(scene, image, key):
    """Ask Flash for semantic boxes in the original, frozen source image."""
    if scene != "solve":
        raise ProviderError(422, "整图识别仅用于用户确认的题号识别。")
    if not key:
        raise ProviderError(503, "请先配置 DeepSeek API 密钥。")
    if not image:
        raise ProviderError(422, "请先定格一张图片。")
    check_image(image)
    subject = "每道完整题目的区域（包含相关条件、图表和选项），label 用题号或短标题"
    instruction = ('定位图像中的目标。只输出 JSON 对象 {"targets":[{"label":"名称",'
                   '"box":[left,top,right,bottom]}]}。坐标为画面左上为原点，左右由 0 到 1000，'
                   '上下由 0 到 1000。无可确认的目标则返回空数组。最多 20 项。')
    content = [{"type": "text", "text": "提取" + subject + "。"},
               {"type": "image_url", "image_url": {"url": image}}]
    raw = complete(key, MODELS["flash"], instruction, content, reading=True)
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.partition("\n")[2].rsplit("```", 1)[0].strip()
    try:
        items = json.loads(raw)["targets"]
        if not isinstance(items, list):
            raise TypeError
    except (ValueError, KeyError, TypeError) as exc:
        raise ProviderError(502, "模型未返回有效区域，请重试或直接手动框选。") from exc
    targets = []
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        box, label = item.get("box"), item.get("label")
        if not isinstance(label, str) or not label.strip() or not isinstance(box, list) or len(box) != 4:
            continue
        if not all(type(v) in (int, float) and -10000 <= v <= 10000 and math.isfinite(v) for v in box):
            continue
        left, top, right, bottom = [min(1.0, max(0.0, value / 1000)) for value in box]
        if right - left < .005 or bottom - top < .005:
            continue
        targets.append({"id": f"region-{len(targets) + 1}", "label": label.strip()[:80],
                        "x": left, "y": top, "width": right-left, "height": bottom-top})
    return {"targets": targets}
