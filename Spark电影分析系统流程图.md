# Spark 电影分析系统端到端流程图

```mermaid
flowchart TD
    subgraph WIN1["Windows · 开发与提交"]
        A["编写 PySpark 热门榜作业"]
        B["通过 SSH 同步代码并提交作业"]
        A --> B
    end

    subgraph VM["虚拟机 · 分布式计算"]
        C["node01 执行 spark-submit --master yarn"]
        D["YARN 分配资源并运行 PySpark 作业"]
        E[("HDFS 原始数据<br/>movies.csv · ratings.csv")]
        F[("HDFS 新项目批次目录<br/>热门榜结果 + 批次信息")]
        G["node01 将批次结果导出到本地磁盘"]
        C --> D
        E -->|"读取"| D
        D -->|"计算评分次数 Top 10 和均分"| F
        F --> G
    end

    subgraph WIN2["Windows · 导入与展示"]
        H["通过 SCP 拉回结果和日志<br/>保存到 artifacts/run_id/"]
        I["独立核对榜单和评分次数"]
        J[("MySQL · 按批次导入")]
        K["Flask API 读取已完整导入的批次"]
        L["浏览器 · ECharts 展示热门榜和批次编号"]
        H --> I -->|"核对通过"| J --> K --> L
    end

    B --> C
    G --> H
```

答辩时可以沿着 **页面批次编号 → 本机结果文件 → YARN 应用 ID**，追溯榜单对应的 Spark 作业。后续加入统计、聚类和 ALS 推荐时，继续沿用这条提交、回传和展示链路。
