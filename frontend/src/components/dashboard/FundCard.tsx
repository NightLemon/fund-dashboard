import { useNavigate } from "react-router-dom";
import { Card, Tag, Typography } from "antd";
import type { FundWithEstimation } from "../../api/types";
import dayjs from "dayjs";

const { Text, Title } = Typography;

interface Props {
  fund: FundWithEstimation;
}

export default function FundCard({ fund }: Props) {
  const navigate = useNavigate();
  const isUp =
    fund.estimated_change_pct !== null && fund.estimated_change_pct >= 0;
  const color = isUp ? "#cf1322" : "#3f8600";
  const sign = isUp ? "+" : "";

  return (
    <Card
      hoverable
      onClick={() => navigate(`/fund/${fund.code}`)}
      style={{ width: "100%" }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-start",
          marginBottom: 8,
        }}
      >
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {fund.code}
          </Text>
          <div style={{ fontWeight: 600, fontSize: 15 }}>{fund.name}</div>
        </div>
        {fund.fund_type && <Tag>{fund.fund_type}</Tag>}
        {fund.is_index_fund && fund.tracking_index_name && (
          <Tag color="blue">{fund.tracking_index_name}</Tag>
        )}
      </div>

      {fund.estimated_nav !== null ? (
        <>
          <Title level={3} style={{ margin: "8px 0 4px", color }}>
            {fund.estimated_nav.toFixed(4)}
          </Title>
          <Text style={{ color, fontSize: 16, fontWeight: 500 }}>
            {sign}
            {fund.estimated_change_pct?.toFixed(2)}%
          </Text>
          <div style={{ marginTop: 8 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              基准净值: {fund.base_nav?.toFixed(4)}
            </Text>
            {fund.disclosed_stock_weight !== null && !fund.is_index_fund && (
              <Text
                type="secondary"
                style={{ fontSize: 12, marginLeft: 12 }}
              >
                持仓覆盖: {fund.disclosed_stock_weight?.toFixed(1)}%
              </Text>
            )}
          </div>
          {fund.updated_at && (
            <Text type="secondary" style={{ fontSize: 11, display: "block" }}>
              {dayjs(fund.updated_at).format("HH:mm:ss")} 更新
            </Text>
          )}
        </>
      ) : (
        <Text type="secondary">暂无估值数据</Text>
      )}
    </Card>
  );
}
