import { Row, Col, Empty, Spin } from "antd";
import FundCard from "./FundCard";
import { useFunds } from "../../hooks/useFunds";
import { usePortfolio } from "../../hooks/usePortfolio";

export default function Dashboard() {
  const { data: funds, isLoading } = useFunds();
  const { data: portfolio } = usePortfolio();

  if (isLoading) return <Spin size="large" style={{ display: "block", margin: "100px auto" }} />;
  if (!funds || funds.length === 0) return <Empty description="暂无追踪基金，请前往管理页面添加" />;

  const positionMap = new Map(
    portfolio?.positions.map((p) => [p.fund_code, p]) ?? []
  );

  return (
    <Row gutter={[16, 16]}>
      {funds.map((fund) => (
        <Col key={fund.code} xs={24} sm={12} md={8} lg={6}>
          <FundCard fund={fund} position={positionMap.get(fund.code)} />
        </Col>
      ))}
    </Row>
  );
}
