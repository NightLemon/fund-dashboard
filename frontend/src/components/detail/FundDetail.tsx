import { useParams, useNavigate } from "react-router-dom";
import {
  Card,
  Descriptions,
  Spin,
  Table,
  Tag,
  Typography,
  Button,
  Space,
} from "antd";
import { ArrowLeftOutlined } from "@ant-design/icons";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  CartesianGrid,
} from "recharts";
import { useEstimationDetail, useIntraday, useHoldings } from "../../hooks/useEstimation";
import type { HoldingItem } from "../../api/types";
import dayjs from "dayjs";

const { Title, Text } = Typography;

export default function FundDetail() {
  const { code } = useParams<{ code: string }>();
  const navigate = useNavigate();
  const { data: detail, isLoading: detailLoading } = useEstimationDetail(code!);
  const { data: intraday } = useIntraday(code!);
  const { data: holdings } = useHoldings(code!);

  if (detailLoading) return <Spin size="large" style={{ display: "block", margin: "100px auto" }} />;

  const isUp = detail && detail.estimated_change_pct >= 0;
  const color = isUp ? "#cf1322" : "#3f8600";
  const sign = isUp ? "+" : "";

  const holdingColumns = [
    { title: "股票代码", dataIndex: "stock_code", key: "stock_code", width: 100 },
    { title: "股票名称", dataIndex: "stock_name", key: "stock_name", width: 120 },
    {
      title: "持仓占比(%)",
      dataIndex: "weight_pct",
      key: "weight_pct",
      width: 110,
      render: (v: number) => v.toFixed(2),
      sorter: (a: HoldingItem, b: HoldingItem) => a.weight_pct - b.weight_pct,
    },
    {
      title: "现价",
      dataIndex: "current_price",
      key: "current_price",
      width: 90,
      render: (v: number | null) => v?.toFixed(2) ?? "--",
    },
    {
      title: "涨跌幅(%)",
      dataIndex: "change_pct",
      key: "change_pct",
      width: 100,
      render: (v: number | null) => {
        if (v === null) return "--";
        const c = v >= 0 ? "#cf1322" : "#3f8600";
        return <Text style={{ color: c }}>{v >= 0 ? "+" : ""}{v.toFixed(2)}</Text>;
      },
      sorter: (a: HoldingItem, b: HoldingItem) => (a.change_pct ?? 0) - (b.change_pct ?? 0),
    },
    {
      title: "贡献(bp)",
      dataIndex: "contribution",
      key: "contribution",
      width: 100,
      render: (v: number | null) => {
        if (v === null) return "--";
        const c = v >= 0 ? "#cf1322" : "#3f8600";
        return <Text style={{ color: c }}>{v >= 0 ? "+" : ""}{(v * 100).toFixed(2)}</Text>;
      },
      sorter: (a: HoldingItem, b: HoldingItem) => Math.abs(b.contribution ?? 0) - Math.abs(a.contribution ?? 0),
      defaultSortOrder: "ascend" as const,
    },
  ];

  const chartData = intraday?.map((p) => ({
    time: dayjs(p.time).format("HH:mm"),
    nav: p.estimated_nav,
    change: p.estimated_change_pct,
  }));

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate("/")}>
        返回
      </Button>

      {detail && (
        <Card>
          <Descriptions
            title={
              <span>
                {detail.fund_name}{" "}
                <Tag>{detail.fund_code}</Tag>
              </span>
            }
            column={{ xs: 1, sm: 2, md: 3 }}
          >
            <Descriptions.Item label="估算净值">
              <Title level={4} style={{ margin: 0, color }}>
                {detail.estimated_nav.toFixed(4)}
              </Title>
            </Descriptions.Item>
            <Descriptions.Item label="估算涨跌">
              <Text style={{ color, fontSize: 16 }}>
                {sign}{detail.estimated_change_pct.toFixed(2)}%
              </Text>
            </Descriptions.Item>
            <Descriptions.Item label="基准净值">
              {detail.base_nav.toFixed(4)}
            </Descriptions.Item>
            <Descriptions.Item label="持仓季度">
              {detail.holdings_quarter}
            </Descriptions.Item>
            <Descriptions.Item label="持仓覆盖">
              {detail.disclosed_stock_weight.toFixed(1)}%
            </Descriptions.Item>
            <Descriptions.Item label="更新时间">
              {dayjs(detail.updated_at).format("HH:mm:ss")}
            </Descriptions.Item>
          </Descriptions>
        </Card>
      )}

      {chartData && chartData.length > 0 && (
        <Card title="日内估值走势">
          <ResponsiveContainer width="100%" height={300}>
            <LineChart data={chartData}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="time" tick={{ fontSize: 12 }} />
              <YAxis domain={["auto", "auto"]} tick={{ fontSize: 12 }} />
              <Tooltip />
              <Line
                type="monotone"
                dataKey="nav"
                stroke="#1677ff"
                dot={false}
                strokeWidth={2}
              />
            </LineChart>
          </ResponsiveContainer>
        </Card>
      )}

      <Card title="持仓明细">
        <Table
          dataSource={holdings}
          columns={holdingColumns}
          rowKey="stock_code"
          pagination={false}
          size="small"
          scroll={{ x: 600 }}
        />
      </Card>
    </Space>
  );
}
