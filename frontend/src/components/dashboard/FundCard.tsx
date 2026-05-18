import { useNavigate } from "react-router-dom";
import { Card, Tag, Typography } from "antd";
import type { FundView, PositionView } from "../../api/types";

const { Text, Title } = Typography;

interface Props {
  fund: FundView;
  position?: PositionView;
}

export default function FundCard({ fund, position }: Props) {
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
      styles={{ body: { padding: 14 } }}
    >
      <div style={{ marginBottom: 8 }}>
        <Text type="secondary" style={{ fontSize: 12 }}>
          {fund.code}
        </Text>
        <div style={{ fontWeight: 600, fontSize: "clamp(13px, 3.6vw, 15px)" }}>
          {fund.name}
        </div>
        {fund.fund_type && (
          <div style={{ marginTop: 4 }}>
            <Tag style={{ margin: 0 }}>{fund.fund_type}</Tag>
          </div>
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
            <Text type="secondary" style={{ fontSize: 12, display: "block" }}>
              基准净值: {fund.base_nav?.toFixed(4) ?? "--"}
              {fund.base_nav_date && (
                <span style={{ marginLeft: 8 }}>({fund.base_nav_date})</span>
              )}
            </Text>
          </div>
          {fund.updated_at && (
            <Text type="secondary" style={{ fontSize: 11, display: "block" }}>
              {fund.updated_at} 更新
            </Text>
          )}
          {position && position.profit_loss !== null && (
            <div
              style={{
                marginTop: 6,
                padding: "4px 8px",
                background: "#fafafa",
                borderRadius: 4,
                fontSize: 12,
              }}
            >
              <Text
                style={{
                  color: position.profit_loss >= 0 ? "#cf1322" : "#3f8600",
                  fontWeight: 500,
                }}
              >
                {position.profit_loss >= 0 ? "+" : ""}
                {position.profit_loss.toFixed(2)}
              </Text>
              <Text type="secondary" style={{ marginLeft: 8, fontSize: 11 }}>
                {position.profit_loss_pct !== null
                  ? `${position.profit_loss_pct >= 0 ? "+" : ""}${position.profit_loss_pct.toFixed(2)}%`
                  : ""}
              </Text>
              <Text type="secondary" style={{ marginLeft: 8, fontSize: 11 }}>
                {position.shares.toFixed(0)}份
              </Text>
            </div>
          )}
        </>
      ) : (
        <Text type="secondary">暂无估值数据</Text>
      )}
    </Card>
  );
}
