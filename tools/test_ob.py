"""Offline Windows launcher for the WorkFollow OceanBase Oracle read adapter."""
import getpass
import os
from pathlib import Path
import socket
import sys
from time import monotonic
import warnings

ROOT = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "knowledge-log-analysis" / "scripts"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor" / "pymysql-1.2.4-py3-none-any.whl"))
from runtime import oceanbase_oracle_query as ob

def prompt(label,default=""):
    return input(label+" ").strip() or default

def check(spec,log):
    step="配置校验"
    raw=None
    cur=None
    ok=False
    try:
        ob.validate(spec)
        step="TCP 端口"
        with socket.create_connection((spec["host"],spec["port"]),timeout=5):
            pass
        log("[OK] TCP 端口可达")
        step="驱动加载、登录与会话初始化"
        driver=spec["driver"]
        if driver=="pymysql_ob":
            import pymysql
            raw=ob.connect_python(spec["host"],spec["port"],spec["username"],spec["password"],spec.get("schema"))
        else:
            raw=ob.open_ob(spec)[0].raw
        log("[OK] 登录与会话初始化")
        step="只读事务"
        cur=raw.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        log("[OK] 只读事务已开启")
        step="Oracle 语法和重复参数"
        cursor=ob.Cursor(cur,driver)
        rows,_=cursor.ob_execute("SELECT :n + :n FROM DUAL WHERE SYS_CONTEXT('USERENV','CURRENT_SCHEMA') IS NOT NULL",{"n":7},monotonic()+12,1,True)
        if not rows or int(rows[0][0])!=14:
            raise ValueError()
        log("[OK] Oracle 函数、DUAL、重复参数结果正确")
        step="授权对象与字典读取"
        rows,_=cursor.ob_execute(ob.oracle.OBJECTS,{"owner":None,"obj":None},monotonic()+12,1,False)
        if not rows:
            log("[注意] 字典查询成功，但没有可见业务对象。请核对只读授权。")
        else:
            step="列信息、注释与约束"
            params={"owner":rows[0][0],"obj":rows[0][1]}
            for sql in (ob.oracle.COLUMNS,ob.oracle.COMMENTS,ob.oracle.KEYS):
                result,_=cursor.ob_execute(sql,params,monotonic()+12,1,False)
                if sql==ob.oracle.COLUMNS and not result:
                    raise ValueError()
            log("[OK] 读取到授权对象及列信息，注释与约束查询成功")
            ok=True
    except Exception as exc:
        code=exc.args[0] if exc.args and type(exc.args[0]) is int else None
        log("[失败] "+step+" ("+type(exc).__name__+(", "+str(code) if code else "")+")")
        if code==1045:
            log("请确认账号、租户、集群和密码。请勿连续重试。")
        elif isinstance(exc,ImportError):
            log("请完整解压安装包，检查驱动依赖。")
        elif step=="TCP 端口":
            log("请检查主机、端口和网络连通性。")
        elif step=="配置校验":
            log("请检查主机名、端口、账号格式和 Schema，使用非管理员只读账号。")
        elif spec["driver"]=="pymysql_ob":
            log("请核实 Oracle 租户兼容性及只读授权，必要时手动使用 JDBC 对照。")
        else:
            log("请检查 Java、驱动 JAR、账号、租户及只读授权。")
    finally:
        if raw is not None:
            for handle,method in ((cur,"close"),(raw,"rollback"),(raw,"close")):
                if handle is not None:
                    try:
                        getattr(handle,method)()
                    except Exception:
                        log("[失败] 会话清理 "+method)
                        ok=False
    return ok

def main():
    driver="jaydebeapi" if "--jdbc" in sys.argv else "pymysql_ob"
    lines=[]
    def log(text):
        print(text)
        lines.append(text)
    log("OceanBase Oracle 只读验证 | "+driver+" | Python "+sys.version.split()[0])
    print("仅限已授权的可信内网。使用只读账号。不会读取业务行或输出连接信息。")
    spec=dict(engine="oceanbase_oracle",system="test",application="test",environment="test",driver=driver)
    if driver=="jaydebeapi":
        jar=Path(prompt("OceanBase JDBC JAR 完整路径：").strip('"'))
        if not jar.is_file():
            print("找不到 JAR 文件。")
            return 2
        spec["jdbc_jar"]=str(jar.resolve())
    spec["host"]=prompt("主机 IP 或域名：")
    port=prompt("端口 [2883]：","2883")
    spec["port"]=int(port) if port.isdecimal() and len(port)<=5 else 0
    spec["username"]=prompt("只读账号，例如 USER@TENANT#CLUSTER：")
    schema=prompt("Schema（可留空）：")
    if schema:
        spec["schema"]=schema
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        spec["password"]=getpass.getpass("密码（输入时不显示）：")
    ok=check(spec,log)
    log("[通过] 已完成只读验证" if ok else "[未通过] 请查看上方阶段信息")
    path=ROOT/("result-"+driver+".txt")
    try:
        path.write_text("\n".join(lines)+"\n",encoding="utf-8-sig")
        print("脱敏结果已保存到 "+path.name)
    except OSError:
        print("当前目录无法写入结果文件，请参考屏幕结果。")
    return 0 if ok else 1

if __name__=="__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt,EOFError,getpass.GetPassWarning):
        print("输入取消或终端不支持隐藏密码。")
        sys.exit(2)
