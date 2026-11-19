# 会话与页面脚本

从老系统复制过来，改由新框架调用：

- `video-platform-direct.py`：编排入口，动作 `submit` / `poll` / `fetch` / `resume`；
- `creative_session_api.py`：Creative Studio 会话接口（就绪、上传、提交、轮询、下载）；
- `creative_stage_frame.py`：首帧分块上传；
- `creative_target.py`：定位任务绑定的页面 target；
- `page_bridge.py`：把 `page visit/exec` 转成调试端口上的 CDP 调用；
- `creative-*.js`：页面侧脚本。

调用方式：`ctx.script` 起 Python 进程，参数带 `--debug-port`（执行已借窗口的调试端口）、`--store-id`、`--api-start`、`--result`。
