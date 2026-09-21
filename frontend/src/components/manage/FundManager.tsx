import { useState } from "react";
import {
  Card,
  Input,
  List,
  Button,
  Space,
  Tag,
  Popconfirm,
  message,
  Alert,
} from "antd";
import { errorMessage } from "../../api/validation";
import FundDataNotice from "../common/FundDataNotice";
import { PlusOutlined, DeleteOutlined, SearchOutlined } from "@ant-design/icons";
import {
  useFunds,
  useAddFund,
  useRemoveFund,
  useSearchFunds,
} from "../../hooks/useFunds";

export default function FundManager() {
  const [searchText, setSearchText] = useState("");
  const { data: funds, isLoading, error: fundsError } = useFunds();
  const { data: searchResults, isLoading: searching, error: searchError, refetch } = useSearchFunds(searchText);
  const addMutation = useAddFund();
  const removeMutation = useRemoveFund();

  const trackedCodes = new Set(funds?.map((f) => f.code) ?? []);

  const handleAdd = async (code: string) => {
    try {
      await addMutation.mutateAsync(code);
      message.success("添加成功");
    } catch (error) {
      message.error(errorMessage(error));
    }
  };

  const handleRemove = async (code: string) => {
    try {
      await removeMutation.mutateAsync(code);
      message.success("已移除");
    } catch (error) {
      message.error(errorMessage(error));
    }
  };

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Card title="搜索添加基金">
        <Input
          prefix={<SearchOutlined />}
          placeholder="输入基金代码或名称搜索"
          value={searchText}
          onChange={(e) => setSearchText(e.target.value)}
          allowClear
          size="large"
        />
        {searchText.trim().length >= 2 && (searchError ? (
          <Alert type="error" showIcon message="搜索失败" description={searchError.message}
            action={<Button size="small" onClick={() => void refetch()}>重试</Button>}
            style={{ marginTop: 12 }} />
        ) : (
          <List
            loading={searching}
            dataSource={searchResults ?? []}
            locale={{ emptyText: searching ? "正在搜索…" : "未找到匹配基金，请核对代码或名称" }}
            style={{ marginTop: 12 }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  trackedCodes.has(item.code) ? (
                    <Tag color="green">已追踪</Tag>
                  ) : (
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      size="small"
                      loading={addMutation.isPending}
                      disabled={!!fundsError}
                      onClick={() => handleAdd(item.code)}
                    >
                      添加
                    </Button>
                  ),
                ]}
              >
                <List.Item.Meta
                  title={`${item.code} ${item.name}`}
                  description={item.fund_type}
                />
              </List.Item>
            )}
          />
        ))}
      </Card>

      <Card title="已追踪基金">
        {fundsError ? <Alert type="error" showIcon message="基金列表加载失败" description={fundsError.message} /> : (
        <List
          loading={isLoading}
          dataSource={funds ?? []}
          locale={{ emptyText: "暂无追踪基金" }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Popconfirm
                  title="确定移除？"
                  description="移除仅取消追踪，不会删除持仓；如有持仓，请先到「持仓」页手动删除。"
                  okText="移除基金"
                  cancelText="取消"
                  onConfirm={() => handleRemove(item.code)}
                >
                  <Button
                    danger
                    icon={<DeleteOutlined />}
                    size="small"
                    loading={removeMutation.isPending}
                  >
                    移除
                  </Button>
                </Popconfirm>,
              ]}
            >
              <List.Item.Meta
                title={`${item.code} ${item.name}`}
                description={
                  <>
                  {item.estimated_nav !== null
                    ? `估算净值: ${item.estimated_nav.toFixed(4)}${
                        item.estimated_change_pct !== null
                          ? ` (${item.estimated_change_pct >= 0 ? "+" : ""}${item.estimated_change_pct.toFixed(2)}%)`
                          : ""
                      }`
                    : item.base_nav !== null ? `已公布净值: ${item.base_nav.toFixed(4)}（${item.base_nav_date}）` : "暂无有效净值"}
                  <FundDataNotice fund={item} compact />
                  </>
                }
              />
            </List.Item>
          )}
        />
        )}
      </Card>
    </Space>
  );
}
