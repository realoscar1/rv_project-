#!/usr/bin/env python
# #################################################
## FUNCTIONS USED IN VEHICLE - Motor control
#################################################

import time
import in_vehicle_network.obd2 as obd2
import in_vehicle_network.obu_hw_config as obu
import application.app_config as app_conf
import application.app_config_obu as app_obu_conf
import math

if app_conf.local_test:
    RASPBERRY=False
else:
    RASPBERRY = True
    import RPi.GPIO as GPIO


#speed variation 
delta_speed = 10


#################################################
#  GPIO CONTROL FUNCTIONS - control the HW
#################################################
#------------------------------------------------------------------------------------------------
# init_gpio- configure GPIO pins used to control the car
#------------------------------------------------------------------------------------------------
def init_gpio():

    if (RASPBERRY==False):
        return
    GPIO.setmode(GPIO.BOARD)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio BOARD')

    # enable pin
    GPIO.setup(obu.standby, GPIO.OUT)
    GPIO.output(obu.standby, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  standby pin ', obu.standby, 'OUT LOW')

    #Motor A - traction motor pins
    #pwm_tm - movement control
    GPIO.setup(obu.pwm_tm, GPIO.OUT)
    GPIO.output(obu.pwm_tm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  pwm_tm ', obu.pwm_tm,  'pwm_dm ', obu.pwm_dm,'OUT LOW')

    #in1_tm - backward movement
    GPIO.setup(obu.in1_tm, GPIO.OUT)
    GPIO.output(obu.in1_tm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  in1_tm pin ', obu.in1_tm, 'OUT LOW')

    #in2_tm - forward movement
    GPIO.setup(obu.in2_tm, GPIO.OUT)
    GPIO.output(obu.in2_tm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  in2_tm pin ', obu.in2_tm, 'OUT LOW')

    #Motor B - direction motor pins
    #pwm_dm  - movement control
    GPIO.setup(obu.pwm_dm, GPIO.OUT)
    GPIO.output(obu.pwm_dm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  pwm_dm ', obu.pwm_dm, 'OUT LOW')

    #in1_dm - turn left
    GPIO.setup(obu.in1_dm, GPIO.OUT)
    GPIO.output(obu.in1_dm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  in1_dm pin ', obu.in1_dm, 'OUT LOW')

    #ini1_dm - turn right
    GPIO.setup(obu.in2_dm, GPIO.OUT)
    GPIO.output(obu.in2_dm, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:  init_gpio  in2_dm pin ', obu.in2_dm, 'OUT LOW')

    return True

#------------------------------------------------------------------------------------------------
# init_pwm - configure pwm for speed variation
#------------------------------------------------------------------------------------------------
def init_pwm (speed, pwm_tm, pwm_dm):
    
    if (RASPBERRY==False):
        return -1, -1
    pwm_tm_control = GPIO.PWM (pwm_tm, speed)
    pwm_tm_control.start(0)  # Traction starts stopped.
    if (app_conf.debug_gpio):
        print ('gpio control functions:    init_pwn  pwm_tm_control ', pwm_tm_control, '   speed ', speed)
    
    pwm_dm_control = GPIO.PWM (pwm_dm, speed)
    pwm_dm_control.start(0)  # Steering is powered only during a pulse.
    if (app_conf.debug_gpio):
        print ('gpio control functions:    init_pwn  ipwm_dm_control', pwm_dm_control, '   speed ', speed)  
    return pwm_tm_control, pwm_dm_control

#------------------------------------------------------------------------------------------------
# activate - activate movement by seting the standby pin oh the H-bridge 
#------------------------------------------------------------------------------------------------
def activate():
    if (RASPBERRY==True):
        GPIO.output(obu.standby, GPIO.HIGH)
    if (app_conf.debug_gpio):
        print ('gpio control functions:   activate   standby ', obu.standby, ' HGH') 

#------------------------------------------------------------------------------------------------
# deactivate - deactivate movement by resseting the standby pin oh the H-bridge 
#------------------------------------------------------------------------------------------------
def deactivate():
    if (RASPBERRY==True):
        GPIO.output(obu.standby, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:   deactivate   standby ', obu.__file__standby, ' LOW')

#------------------------------------------------------------------------------------------------
# move - control the vehicle movement, by seting one of the entries and the enable of the H-bridge IC circuit (A or B)
#------------------------------------------------------------------------------------------------
def move(on,off,pwm):

    if (RASPBERRY==True):
        GPIO.output(pwm, GPIO.HIGH)
        GPIO.output(off, GPIO.LOW)
        GPIO.output(on, GPIO.HIGH)
    if (app_conf.debug_gpio):
        print ('gpio control functions:    move  pwm ', pwm, ' HIGH     pin1 ', off, ' LOW   pin 2', on, 'HIGH')  
    return

#------------------------------------------------------------------------------------------------
# stop - stop the vehicle movement, by reseting all the pins of the H-bridge IC that controls the traction motor
#------------------------------------------------------------------------------------------------
def stop(in1, in2, pwm):

    if (RASPBERRY==True):
        GPIO.output(pwm, GPIO.LOW)
        GPIO.output(in1, GPIO.LOW)
        GPIO.output(in2, GPIO.LOW)
    if (app_conf.debug_gpio):
        print ('gpio control functions:    stop  pwm ', pwm, ' LOW     pin1 ', in1, ' LOW   pin 2', in2, 'LOW')  
    return True

#------------------------------------------------------------------------------------------------
# change_speed - change the the vehicle vehicle speed by modyfing the duty clycle of the traction motor 
#------------------------------------------------------------------------------------------------
def change_speed(speed, pwm_control):

    if (RASPBERRY==True):
        pwm_control.ChangeDutyCycle(speed)
    if (app_conf.debug_gpio):
        print ('gpio control functions:   change_speed pwm ', pwm_control, ' speed ',speed)  
    return speed

#------------------------------------------------------------------------------------------------
# exit_gpio - cancel gpio configuration 
#------------------------------------------------------------------------------------------------
def exit_gpio():
    if (RASPBERRY==True):
        GPIO.cleanup()
    if (app_conf.debug_gpio):
        print ('gpio control functions:   exit_gpio   cleanup ')  



#################################################
# HIGH LEVEL CAR CONTROL FUNCTIONS - called by application layer protocol 
#################################################
#------------------------------------------------------------------------------------------------
# open_vehicle - 
#------------------------------------------------------------------------------------------------
def open_vehicle(obd_2_interface):
    
    init_gpio()
    pwm_tm_control, pwm_dm_control = init_pwm(100, obu.pwm_tm, obu.pwm_dm)  # Preserve original PWM frequency and steering duty.
    obd_2_interface['steering_wheel'] = None  # Physical angle is unknown after opening.
    obd_2_interface['vehicle_status']=obd2.opened
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  open_vehicle        status: opened')
        print (' obu_control functions: obd_2_interface ', obd_2_interface) 
    return pwm_tm_control, pwm_dm_control, obd_2_interface

#------------------------------------------------------------------------------------------------
# close_vehicle - 
#------------------------------------------------------------------------------------------------
def close_vehicle(obd_2_interface):

    exit_gpio()
    obd_2_interface['vehicle_status']=obd2.closed
    obd_2_interface['speed']=0
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  close_vehicle        status: closed')
        print (' obu_control functions: obd_2_interface ', obd_2_interface) 
    return obd_2_interface

#------------------------------------------------------------------------------------------------
# turn_vehicle_on - 
#------------------------------------------------------------------------------------------------
def turn_vehicle_on(obd_2_interface):
    
    activate()
    obd_2_interface['vehicle_status']=obd2.ready
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  turn_vehicle_on        status: ready')
        print (' obu_control functions: obd_2_interface ', obd_2_interface) 
    return obd_2_interface

#------------------------------------------------------------------------------------------------
# turn_vehicle_off - 
#------------------------------------------------------------------------------------------------
def turn_vehicle_off(obd_2_interface, pwm_control):

    stop_vehicle(obd_2_interface, pwm_control)
    deactivate()

    obd_2_interface['vehicle_status']=obd2.not_ready
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  turn_vehicle_off       status: not_ready') 
        print (' obu_control functions: obd_2_interface ', obd_2_interface) 
    return obd_2_interface

#------------------------------------------------------------------------------------------------
# new_movement- 
#------------------------------------------------------------------------------------------------
def new_movement(new_move, obd_2_interface, pwm_control, cruise_speed):

    # The traction PWM pin is controlled exclusively by PWM, not GPIO.HIGH.
    if new_move not in ('f', 'b'):
        return obd_2_interface
    if RASPBERRY:
        if new_move != obd_2_interface['direction'] or obd_2_interface['vehicle_status'] != obd2.moving:
            change_speed(0, pwm_control)
            on, off = (obu.in2_tm, obu.in1_tm) if new_move == 'f' else (obu.in1_tm, obu.in2_tm)
            GPIO.output(off, GPIO.LOW)
            GPIO.output(on, GPIO.HIGH)
    change_speed(cruise_speed, pwm_control)
    obd_2_interface['speed']=cruise_speed
    obd_2_interface['speed_var']=0
    obd_2_interface['vehicle_status']=obd2.moving
    obd_2_interface['direction']=new_move
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  new movement ', new_move, '  status: moving')
        print (' obu_control functions: obd_2_interface ', obd_2_interface) 
    return obd_2_interface

#------------------------------------------------------------------------------------------------
# new_direction - 
#------------------------------------------------------------------------------------------------
def new_direction(new_dir, obd_2_interface, pwm_control):

    positions = {obd2.left: -1, obd2.front: 0, obd2.right: 1}
    target = obd2.front if new_dir == 'c' else new_dir
    if target not in positions:
        return obd_2_interface

    current = obd_2_interface.get('steering_wheel')
    if current not in positions:
        if target == obd2.front:
            print('Steering position unknown. First use l or r to establish a reference.')
            return obd_2_interface
        # From an unknown angle, make a bounded full-travel pulse.
        delta = positions[target] * 2
    else:
        delta = positions[target] - positions[current]

    if delta == 0:
        print('Steering already at the estimated target.')
        return obd_2_interface

    half_time = (app_obu_conf.steering_right_half_time if delta > 0
                 else app_obu_conf.steering_left_half_time)
    duration = abs(delta) * half_time
    duty = app_obu_conf.steering_pwm
    # Reject invalid settings; never leave the motor energized indefinitely.
    if not (math.isfinite(duration) and 0 < duration <= 1.0 and 0 < duty <= 100):
        print('Invalid steering calibration; no movement performed.')
        return obd_2_interface

    on, off = (obu.in2_dm, obu.in1_dm) if delta > 0 else (obu.in1_dm, obu.in2_dm)
    obd_2_interface['steering_wheel'] = None
    try:
        if RASPBERRY:
            pwm_control.ChangeDutyCycle(0)
            GPIO.output(off, GPIO.LOW)
            GPIO.output(on, GPIO.HIGH)
            pwm_control.ChangeDutyCycle(duty)
        time.sleep(duration)
    finally:
        if RASPBERRY:
            pwm_control.ChangeDutyCycle(0)
            GPIO.output(obu.in1_dm, GPIO.LOW)
            GPIO.output(obu.in2_dm, GPIO.LOW)

    obd_2_interface['steering_wheel'] = target
    if target in (obd2.left, obd2.right):
        heading = obd_2_interface['heading']
        obd_2_interface['heading'] = obd2.next_heading[target][heading]
    obd_2_interface['time'] = time.time()
    print('Estimated steering position:', 'center' if target == obd2.front else target)
    return obd_2_interface


#------------------------------------------------------------------------------------------------
# new_speed - 
#------------------------------------------------------------------------------------------------
def new_speed(move_command, obd_2_interface, pwm_control):

    # The configured cruising speed is fixed; 's' still stops the car.
    print('Speed is fixed. Use s to stop the car.')
    obd_2_interface['speed_var']=0
    return obd_2_interface


#------------------------------------------------------------------------------------------------
# stop_vehicle - 
#------------------------------------------------------------------------------------------------
def stop_vehicle(obd_2_interface, pwm_control):

    change_speed(0, pwm_control)
    if RASPBERRY:
        GPIO.output(obu.in1_tm, GPIO.LOW)
        GPIO.output(obu.in2_tm, GPIO.LOW)
    obd_2_interface['speed']=0
    obd_2_interface['speed_var']=0
    obd_2_interface['vehicle_status']=obd2.stoped
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  stop             status: stoped ')
        print (' obu_control functions: obd_2_interface ', obd_2_interface)
    return obd_2_interface
 

#################################################
# OBD2 INTERFACE - obd2 bus
# obd_2_interface: speed, speed_var, direction, steering_wheel, heading,  vehicle_status
#################################################
def init_vehicle_info(obd_2_interface):
    
    obd_2_interface['speed']=0
    obd_2_interface['speed_var']=0
    obd_2_interface['steering_wheel']=None
    obd_2_interface['vehicle_status']=obd2.closed
    obd_2_interface['time']=time.time()
    if (app_conf.debug_obu_control):
        print ('obu control functions:  init_vehicle            status: closed ')
        print (' obu_control functions: obd_2_interface ', obd_2_interface)    
    return obd_2_interface


def get_vehicle_complete_info(obd_2_interface):

    node_type=obd_2_interface['node_type']

    speed=obd_2_interface['speed']
    speed_var=obd_2_interface['speed_var']
    dir=obd_2_interface['direction']
    steer_wheel=obd_2_interface['steering_wheel']
    head=obd_2_interface['heading']
    vehicle_st=obd_2_interface['vehicle_status']
    time_obd2=obd_2_interface['time'] 
    return node_type, speed, speed_var, dir, steer_wheel, head, vehicle_st, time_obd2

def get_vehicle_info(obd_2_interface):
 
    speed=obd_2_interface['speed']
    dir=obd_2_interface['direction']
    head=obd_2_interface['heading']
    return speed, dir, head

def set_vehicle_info(speed, dir,  head, obd_2_interface):

    obd_2_interface['speed']=speed
    obd_2_interface['direction']=dir
    obd_2_interface['heading']=head
    obd_2_interface['time']=time.time()
    return obd_2_interface

def set_vehicle_complete_info(speed, speed_var, dir, steer_wheel, head, vehicle_st, obd_2_interface):

    obd_2_interface['speed']=speed
    obd_2_interface['speed_var']=speed_var
    obd_2_interface['direction']=dir
    obd_2_interface['steering_wheel']=steer_wheel
    obd_2_interface['heading']=head
    obd_2_interface['vehicle_status']=vehicle_st
    obd_2_interface['time']=time.time() 
    return obd_2_interface
 

def init_obd_2_interface(obd_2_interface):
    
    obd_2_interface['speed_var']=0
    obd_2_interface['steering_wheel']=obd2.front
    obd_2_interface['vehicle_status']=obd2.closed
    return obd_2_interface
