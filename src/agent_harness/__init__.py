"""通用 Harness 运行包。

上游 CLI/API 提交任务；runtime 装配 graph 和 agent；验证器依据契约决定交付。
配置与适配器均独立于业务；旧实验工程不参与新运行包的导入或执行。
导入包不会连接模型、数据库或启动后台服务。
"""

__version__ = "0.1.0"

from .compat.legacy import install as _install_legacy_paths
_install_legacy_paths()
del _install_legacy_paths
