"""提供安全的错误分类与可执行提示，不序列化原始异常。"""


class ModelOutputLimitError(ValueError):
    """模型单次输出被截断，不能将不完整操作交给工具执行。"""


def describe_review_failure(error):
    diagnosis=describe_failure(error)
    if type(error).__name__ in {'ReviewProtocolError','ValidationError','LengthFinishReasonError'}:
        diagnosis.update(category='review_protocol',retryable=False,
            message='内容复核返回的格式或证据不符合检查要求，尚不能确认完成。',
            action='已有文件保留；请管理员检查复核协议与模型输出后再仅重试复核，无需修改业务要求。')
    return diagnosis


def describe_failure(error):
    chain=[];seen=set();cause=error
    while cause is not None and id(cause) not in seen and len(chain)<8:
        seen.add(id(cause));chain.append(type(cause).__name__)
        cause=cause.__cause__ or cause.__context__
    status=getattr(error,'status_code',None)
    # 仅检查文本以分类，不返回服务商响应正文、网址或密钥。
    signal=(str(error)+' '+str(getattr(error,'body',''))).lower()
    names=' '.join(chain).lower()
    category='service_error';retryable=False
    message='服务处理出现异常，本轮未完成。'
    action='请联系管理员检查处理记录；已有任务状态保留，不必盲目修改业务要求。'
    if 'budgetexceedederror' in names:
        category='execution_budget'
        message='本轮调用预算已耗尽，尚未完成验收交付。'
        action='已有文件和执行记录保留；请调整任务范围或为新任务设置合适预算，重复恢复不会重置预算。'
    elif 'modeloutputlimiterror' in names:
        category='model_output_limit'
        message='模型单次输出达到长度上限，未生成完整操作，本轮未完成。'
        action='已有文件和要求保留；请改用局部修改或分段生成后继续，管理员可检查输出长度配置。'
    elif 'context_length' in signal or 'maximum context' in signal:
        category='context_limit'
        message='模型上下文超出可用容量，本轮未完成。'
        action='需要整理上下文或调整模型容量后再继续；重复提交相同内容不能解决。'
    elif any(x in signal for x in ('insufficient_quota','free quota exhausted','quota exceeded')):
        category='model_quota';message='模型 API 可用额度不足，本轮未完成。'
        action='请管理员检查额度、余额和用完即停设置后重试；无需重新上传资料。'
    elif status in (401,403):
        category='model_access';message='模型 API 认证或访问权限未通过，本轮未完成。'
        action='请管理员核对密钥及模型访问资格后重试；无需修改业务要求。'
    elif status==429:
        category='model_rate_limit';retryable=True
        message='模型 API 请求频率受限，本轮未完成。'
        action='稍后重试；管理员可检查并发和限流配置，避免连续提交。'
    elif 'timeout' in names or 'timed out' in signal:
        category='model_timeout';retryable=True
        message='模型 API 响应超时，本轮未完成。'
        action='稍后重试；管理员检查网络路径、请求耗时和模型负载，无需重新上传资料。'
    elif any(x in names for x in ('connectionerror','connecterror','remoteprotocolerror','networkerror')):
        category='model_connection';retryable=True
        message='模型 API 连接失败，本轮未完成。'
        action='已有任务状态保留；稍后可重试。若再次失败，请管理员检查网络、代理和模型服务，不必修改业务要求。'
    elif status and status>=500:
        category='model_unavailable';retryable=True
        message='模型 API 服务暂时不可用，本轮未完成。'
        action='稍后重试；持续失败时由管理员检查服务状态或调整模型来源。'
    return {'category':category,'message':message,'action':action,'retryable':retryable,
            'error_type':type(error).__name__,'cause_types':chain,'http_status':status}
