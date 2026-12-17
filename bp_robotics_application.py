"""Explicit robotics application preparation and confirmation HTTP boundary — DR-154."""
from flask import Blueprint, jsonify

import bp_robotics_common as common
from domain_runs.robotics_application_service import ApplicationService, ApplicationError, require

APPLICATION_STATUS = {'not_found':404,'storage_unavailable':503,'request_conflict':409,'revision_conflict':409,
    'head_conflict':409,'confirmation_required':409,'session_conflict':409,'role_conflict':409,'mode_conflict':409}


def init_app(app,runtime):
    bp=Blueprint('robotics_application',__name__)
    from ontology_assets.lifecycle import LifecycleError
    from asset_lifecycle import failure as lifecycle_failure
    # 输入校验与错误映射由四个机器人蓝图共用;这里只声明本入口的领域错误码与提示。
    common.install(bp,domain_errors=((ApplicationError,APPLICATION_STATUS,400),),
        not_found_message='指定版本或适配记录不存在。',storage_message='适配存储暂不可用。',
        integrity_message='设计来源或应用工件无效。',malformed_message='请求格式不正确。')
    bp.register_error_handler(LifecycleError,lifecycle_failure)
    def service(write=False):
        if write: runtime.writer()
        return ApplicationService(runtime.root,read_only=not write)
    def body(fields,optional=()):
        data=common.json_object(fields,optional)
        # 标识符与引用先核对类型:list/int 不会进入服务后才以 TypeError 失败。
        for key in ('ontology_id','version_id','request_id'):
            if key in data:common.identifier(data[key])
        if 'asset_ref' in data:common.reference(data['asset_ref'])
        if data.get('task_ref') is not None:common.reference(data['task_ref'],('session_id',))
        return data
    prefix='/api/robotics/application-adaptations'
    @bp.post(prefix)
    def prepare():
        data=body(('ontology_id','version_id','mode','task_ref','request_id'))
        state=service(True).prepare(**data,automatic=True)
        return jsonify(state),202 if state['status']=='queued' else 201
    @bp.get(prefix+'/<aid>')
    def read(aid):return jsonify(service().get(aid))
    @bp.post(prefix+'/<aid>/confirm-roles')
    def confirm(aid):
        data=body(('bindings','expected_revision','request_id'))
        return jsonify(service(True).confirm_roles(aid,**data))
    @bp.post(prefix+'/<aid>/submit')
    def submit(aid):
        data=body(('expected_revision','request_id'),optional=('bindings',))
        if 'bindings' in data:require(isinstance(data['bindings'],list))
        return jsonify(service(True).submit(aid,**data)),202
    @bp.post(prefix+'/<aid>/rebase')
    def rebase(aid):
        data=body(('asset_ref','expected_revision','request_id'))
        return jsonify(service(True).rebase(aid,**data))
    @bp.post(prefix+'/<aid>/resume-task')
    def resume(aid):
        data=body(('expected_revision','expected_task_revision','request_id'))
        return jsonify(service(True).resume_task(aid,**data))
    app.register_blueprint(bp)
