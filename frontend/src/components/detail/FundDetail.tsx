import { useParams, useNavigate } from "react-router-dom";
import {
  Card,
  Descriptions,
  Spin,
  Tag,
  Typography,
  Button,
  Space,
  Empty,
  Alert,
} from "antd";
import { ArrowLeftOutlined } from "@ant-design/icons";
import { useFund } from "../../hooks/useFunds";
import { usePortfolio } from "../../hooks/usePortfolio";
import { DATA_SOURCE_LABELS } from "../../api/types";
import { isSnapshotDataMode } from "../../api/snapshot";
import FundDataNotice from "../common/FundDataNotice";

const { Title, Text } = Typography;

export default function FundDetail() {
  const { code } = useParams<{ code: string }>();
  const navigate = useNavigate();
  const { data: fund, isLoading, error } = useFund(code);
  const { data: portfolio } = usePortfolio();
  const position = isSnapshotDataMode()
    ? undefined
    : portfolio?.positions.find((p) => p.fund_code === code);

  if (isLoading) {
    return <Spin size="large" style={{ display: "block", margin: "100px auto" }} />;
  }

  if (!fund) {
    return (
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Button icon={<ArrowLeftOutlined />} onClick={() => navigate("/")}>
          返回
        </Button>
        {error ? <Alert type="error" showIcon message="基金加载失败" description={error.message} />
          : <Empty description="未找到该基金" />}
      </Space>
    );
  }

  const change = fund.estimated_change_pct;
  const isUp = change !== null && change >= 0;
  const color = change === null ? undefined : isUp ? "#cf1322" : "#3f8600";
  const sign = isUp ? "+" : "";

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate("/")}>
        返回
      </Button>

      <Card>
        {error && <Alert type="error" showIcon message="刷新失败，以下为上次结果" description={error.message} />}
        <Descriptions
          title={
            <span>
              {fund.name} <Tag>{fund.code}</Tag>
              {fund.fund_type && <Tag color="blue">{fund.fund_type}</Tag>}
            </span>
          }
          column={{ xs: 1, sm: 2, md: 3 }}
        >
          <Descriptions.Item label="估算净值">
            <Title level={4} style={{ margin: 0, color }}>
              {fund.estimated_nav !== null ? fund.estimated_nav.toFixed(4) : "不可用"}
            </Title>
          </Descriptions.Item>
          <Descriptions.Item label="估算涨跌">
            <Text style={{ color, fontSize: 16 }}>
              {change !== null ? `${sign}${change.toFixed(2)}%` : "--"}
            </Text>
          </Descriptions.Item>
          <Descriptions.Item label="已公布净值">
            {fund.base_nav !== null ? fund.base_nav.toFixed(4) : "--"}
            {fund.base_nav_date && (
              <Text type="secondary" style={{ marginLeft: 8 }}>
                ({fund.base_nav_date})
              </Text>
            )}
          </Descriptions.Item>
          <Descriptions.Item label="公布日涨跌">
            {fund.published_change_pct !== null
              ? `${fund.published_change_pct >= 0 ? "+" : ""}${fund.published_change_pct.toFixed(2)}%`
              : "--"}
          </Descriptions.Item>
          <Descriptions.Item label="估值时间">
            {fund.updated_at ?? "--"}
          </Descriptions.Item>
        </Descriptions>
        <FundDataNotice fund={fund} />
      </Card>

      {position && (
        <Card title="我的持仓">
          <Descriptions column={{ xs: 1, sm: 2, md: 3 }}>
            <Descriptions.Item label="持有份额">
              {position.shares.toFixed(2)}
            </Descriptions.Item>
            <Descriptions.Item label="平均成本">
              {position.avg_cost.toFixed(4)}
            </Descriptions.Item>
            <Descriptions.Item label="成本金额">
              {position.cost_value.toFixed(2)} 元
            </Descriptions.Item>
            <Descriptions.Item label="参考市值">
              {position.current_value !== null
                ? `${position.current_value.toFixed(2)} 元`
                : "--"}
            </Descriptions.Item>
            <Descriptions.Item label="计价依据">
              {position.current_nav !== null ? (
                <>
                  {position.is_estimated ? "估算净值" : "已公布净值"} {position.current_nav.toFixed(4)}
                  <Text type="secondary" style={{ display: "block" }}>
                    {position.nav_date}；{DATA_SOURCE_LABELS[position.nav_source]}
                  </Text>
                </>
              ) : "净值不可用，无法计算市值与盈亏"}
            </Descriptions.Item>
            <Descriptions.Item label="浮盈/亏">
              {position.profit_loss !== null ? (
                <Text
                  style={{
                    color: position.profit_loss >= 0 ? "#cf1322" : "#3f8600",
                    fontWeight: 500,
                  }}
                >
                  {position.profit_loss >= 0 ? "+" : ""}
                  {position.profit_loss.toFixed(2)} 元
                </Text>
              ) : (
                "--"
              )}
            </Descriptions.Item>
            <Descriptions.Item label="收益率">
              {position.profit_loss_pct !== null ? (
                <Text
                  style={{
                    color: position.profit_loss_pct >= 0 ? "#cf1322" : "#3f8600",
                    fontWeight: 500,
                  }}
                >
                  {position.profit_loss_pct >= 0 ? "+" : ""}
                  {position.profit_loss_pct.toFixed(2)}%
                </Text>
              ) : (
                "--"
              )}
            </Descriptions.Item>
          </Descriptions>
        </Card>
      )}
    </Space>
  );
}
