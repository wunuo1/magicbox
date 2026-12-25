#ifndef ACTUATORS_CONTROL_H
#define ACTUATORS_CONTROL_H

#include <vector>
#include <string>
#include <Python.h>

#include "lighting_control/ws2812b.h"
#include "servo_control/hobot_pwm.h"
/* Macro config define */
#define RIGHT_LEG_PIN  33U
#define LEFT_LEG_PIN   32U
/* 两个舵机的中位（PWM 占空比 0~100，默认 9.0 / 7.0）。
   现在可以在控制台「配置 -> 功能配置 -> 手势控制」里改，启动时通过
   ROS 参数 left_duty / right_duty 传进来；这里只作为兜底默认值。 */
#define DEFAULT_LEFT_DUTY   9.0f
#define DEFAULT_RIGHT_DUTY  7.0f

enum class ActuatorsState 
{
    NONE = -1, // 未初始化
    Relaxed = 0,   // 放松
    LiftLeft = 1,  // 抬起左腿
    LiftRight = 2, // 抬起右腿
    Stand = 3,     // 站立
    ShakeLeft = 4, // 抖动左腿
    ShakeRight = 5,// 抖动右腿
    ShakeEars = 6, // 抖动耳朵
    FlashingLight = 7     // 灯光闪烁
};

class ActuatorsControl 
{
    public:
        // 构造函数和析构函数
        ActuatorsControl(int leftLegPin, int rightLegPin,
                         float leftDuty = DEFAULT_LEFT_DUTY,
                         float rightDuty = DEFAULT_RIGHT_DUTY);
        ~ActuatorsControl();
        
        // 初始化函数
        bool initializeLegs();
        
        // 基本动作控制
        void liftLeftLeg(int speed = 100);
        void liftRightLeg(int speed = 100);

        void lowerLeftLeg(int speed = 100);
        void lowerRightLeg(int speed = 100);

        void standStraight();
        void relaxLegs();
        
        // 复合动作
        void shakeEars(int speed = 100);
        
        // 灯光控制
        void flashingLight(int speed = 100);
        void clearGestureLight() { lamp_.clear(); }

        // 舵机控制接口
        void servoControl(int index, float duty);

        // 状态查询
        std::string getCurrentPose() const;


        
    private:
        // 引脚配置
        int leftLegPin;
        int rightLegPin;
        // 舵机中位：所有动作都是在这两个值上加减
        float left_duty_ = DEFAULT_LEFT_DUTY;
        float right_duty_ = DEFAULT_RIGHT_DUTY;
        ActuatorsState robot_legs_state = ActuatorsState::NONE;   
        WS2812B lamp_;
        HobotPWM pwmController_;
};



#endif // ACTUATORS_CONTROL_H
